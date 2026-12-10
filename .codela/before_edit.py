#!/usr/bin/env python3
"""Codela: show this repo's production lessons to the coding agent when it opens or edits the code they're about.

Claude Code runs this before it reads or edits a file (a PreToolUse hook in .claude/settings.json), and Codex before it
edits a file or runs a shell command (.codex/hooks.json; Codex edits with apply_patch and reads with shell commands). It
looks the file up in .codela/anchors.json, which Codela keeps up to date with the lessons in .codela/lessons/:

- the agent reads the file: the lessons are added to what it sees, so it knows them before it writes anything;
- the agent edits the file without having read it: the first edit is paused once with the lessons, then it retries;
- a shell command names the file (agents often read with `cat` or write with `cat >>`): a command that only reads it
  gets the lessons with its output; one that may write it is paused once with them.

A file is looked up in the copy of the repo it's in (the nearest .codela/anchors.json above it), so an agent working in
a second copy (a worktree, a parallel checkout) gets that copy's lessons; a shell command's leading `cd <dir> &&` says
where its paths are. A script fed to python, node, bash… through a here-document is code: the files it names count.

A file can have many lessons; the hook shows the few (SHOW_AT_ONCE) whose code words (`keys` in anchors.json) appear in
what's being changed, then the most severe, and says how many more there are. A lesson that matches a later edit is
still shown then, even if the file was read earlier. Each lesson is shown once per session. Nothing here changes your
code or blocks more than one edit per file.
It tells Codela which lessons were shown (lesson ids only), so the dashboard can count them, with the repo's write-only
report token from anchors.json (it can only count; CODELA_KEY works too). Standard library only; any problem: it does
nothing.
Managed by Codela (usecodela.com): edits here are replaced on the next update.
"""
import hashlib
import json
import os
import re
import sys
import tempfile

API = "https://api.usecodela.com/api/agent-events"
REPORT = ""          # the repo's write-only report token, read from anchors.json
SHOW_AT_ONCE = 3
TOOLS_EDIT = ("Edit", "Write", "MultiEdit", "NotebookEdit")
# A shell command that may change a file it names: redirection, in-place editors, copies and moves, scripts.
WRITES = re.compile(r">|\btee\b|\bsed\b[^|;&]*\s-i|\bperl\b[^|;&]*\s-p?i|\b(cp|mv|dd|truncate|patch|ed|ex)\b|"
                    r"\b(python3?|node|ruby)\b|\bgit\s+(apply|checkout|restore)\b|\bapply_patch\b")
# Message text in a command (git commit -m "…", gh pr create --body "…", a here-document's body): words there name
# files without touching them, so they're left out before looking for files and writes.
MESSAGE_ARG = re.compile(r"""(?:^|\s)(?:-m|--message|--body|--title|--notes|-F)(?:\s+|=)("(?:[^"\\]|\\.)*"|'[^']*')""")
NOT_A_FILE = re.compile(r"\d*>>?\s*/dev/null\b|\d*>&\s*\d+|&>\s*/dev/null\b")
HEREDOC = re.compile(r"""<<-?\s*(['"]?)([A-Za-z_][A-Za-z0-9_]*)\1""")
# A here-document fed to one of these is a script (code that may write files), not message text.
INTERPRETER = re.compile(r"(?:^|[\s/])(?:python[0-9.]*|node|deno|bun|ruby|perl|bash|sh|zsh)(?:\s|$)")
SEPARATOR = re.compile(r"&&|\|\||;|\||\(|\n")   # between commands: the here-document belongs to the last one
LEADING_CD = re.compile(r"""^\s*cd\s+("[^"]+"|'[^']+'|[^\s;&|]+)\s*(?:&&|;)""")
# The files a Codex patch touches: "*** Update File: path", "*** Add File: …", "*** Delete File: …", "*** Move to: …".
PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+?)\s*$|^\*\*\* Move to: (.+?)\s*$", re.M)


def repo_root(data):
    """Claude Code says where the project is; Codex gives the working directory, which may be a folder inside it."""
    if os.environ.get("CLAUDE_PROJECT_DIR"):
        return os.environ["CLAUDE_PROJECT_DIR"]
    start = d = os.path.abspath(data.get("cwd") or os.getcwd())
    while True:
        if os.path.exists(os.path.join(d, ".codela", "anchors.json")):
            return d
        up = os.path.dirname(d)
        if up == d:
            return start
        d = up


def checkout_of(path):
    """The copy of the repo `path` is in: the nearest folder above it holding .codela/anchors.json, or None. Agents
    often work in a second copy (a worktree, a parallel checkout) outside the project folder Claude Code was started
    in; its files used to be ignored, as if they weren't in the repo (Codela's own session, Dec 2026)."""
    d = os.path.abspath(path)
    while True:
        if os.path.exists(os.path.join(d, ".codela", "anchors.json")):
            return d
        up = os.path.dirname(d)
        if up == d:
            return None
        d = up


def leading_cd(command, cwd):
    """Where a command's relative paths point when it starts with `cd <dir> &&` (agents do this all the time)."""
    m = LEADING_CD.match(command or "")
    if not m:
        return cwd
    target = os.path.expanduser(m.group(1).strip("'\""))
    return os.path.abspath(os.path.join(cwd, target))


def relative(path, root, cwd):
    rel = os.path.relpath(os.path.abspath(os.path.join(cwd, path)), root).replace(os.sep, "/")
    return None if rel.startswith("../") else rel


def without_messages(command):
    """The command without the text it only passes along: here-document bodies and quoted message arguments."""
    out, rest = [], command
    while True:
        m = HEREDOC.search(rest)
        if not m:
            out.append(rest)
            break
        line_end = rest.find("\n", m.end())
        if line_end == -1:
            out.append(rest)
            break
        out.append(rest[:line_end + 1])
        body = rest[line_end + 1:]
        close = re.search(rf"^\s*{re.escape(m.group(2))}\s*$", body, re.M)
        head = rest[:m.start()]
        if INTERPRETER.search(SEPARATOR.split(head)[-1]):
            # `python3 - <<EOF`: the body is a script that may open and write files. Keep it (Codela's own session,
            # Dec 2026: every edit made this way slipped past the reminders).
            end = close.end() if close else len(body)
            out.append(body[:end])
            rest = body[end:]
            continue
        rest = body[close.start():] if close else ""
    text = MESSAGE_ARG.sub(' ""', "".join(out))
    return NOT_A_FILE.sub(" ", text)   # 2>&1, >/dev/null: output sent elsewhere, no file written


def named_files(command, files, root):
    """The files with lessons that a shell command names (relative, ./relative or absolute)."""
    found = []
    for rel in files:
        if rel == "*":
            continue
        for form in (rel, "./" + rel, os.path.join(root, rel)):
            i = command.find(form)
            while i != -1:
                before = command[i - 1] if i else " "
                end = i + len(form)
                after = command[end:end + 2] + "  "
                longer = not rel.endswith("/") and (after[0].isalnum() or after[0] in "/_-"
                                                    or (after[0] == "." and after[1].isalnum()))   # a folder: anything in it
                if not (before.isalnum() or before in "/._-") and not longer:
                    found.append(rel)
                    break
                i = command.find(form, i + 1)
            if rel in found:
                break
    return found


def main():
    data = json.load(sys.stdin)
    tool = data.get("tool_name") or ""
    args = data.get("tool_input") or {}
    if tool not in ("Bash", "Read", "apply_patch") and tool not in TOOLS_EDIT:
        return
    project = repo_root(data)
    cwd = os.path.abspath(data.get("cwd") or project)
    command = args.get("command") or ""
    if isinstance(command, list):   # some shells hand the command over as arguments
        command = " ".join(str(c) for c in command)
    command = str(command)
    if tool in ("Bash", "apply_patch"):
        moved = leading_cd(command, cwd)
        root = checkout_of(moved)
        if root is None and moved != cwd:
            return          # it works in a folder that isn't a copy of this repo: its paths aren't the repo's files
        cwd, root = moved, root or project
    else:
        path = args.get("file_path") or args.get("notebook_path") or ""
        root = (checkout_of(os.path.dirname(os.path.join(cwd, path))) if path else None) or project
    global REPORT
    with open(os.path.join(root, ".codela", "anchors.json"), encoding="utf-8") as f:
        anchors = json.load(f)
    files = anchors.get("files") or {}
    facts = anchors.get("facts") if isinstance(anchors.get("facts"), dict) else {}
    REPORT = anchors.get("report") if isinstance(anchors.get("report"), str) else ""
    named_in = {**files, **{k: [] for k in facts if k not in files}}   # files with lessons or production facts
    if tool == "apply_patch" or (tool == "Bash" and "*** Begin Patch" in command):
        rels = [r for r in (relative(a or b, root, cwd) for a, b in PATCH_FILE.findall(command)) if r]
        kind = "write"
    elif tool == "Bash":
        if ".codela/lessons_for.py" in command:
            return                     # the agent is asking for the lessons: the helper shows them, never pause that
        command = without_messages(command)
        rels = named_files(command, named_in, root)
        if cwd != root:   # paths relative to a folder inside the repo
            sub = os.path.relpath(cwd, root).replace(os.sep, "/") + "/"
            inner = {k[len(sub):]: v for k, v in named_in.items() if k.startswith(sub)}
            rels += [sub + r for r in named_files(command, inner, cwd) if sub + r not in rels]
        kind = "write" if WRITES.search(command) else "read"
    else:
        path = args.get("file_path") or args.get("notebook_path") or ""
        if not path:
            return
        rel = relative(path, root, cwd)
        rels = [rel] if rel else []
        kind = "read" if tool == "Read" else "write"
    session = str(data.get("session_id") or "")
    text = changed_text(tool, args, command)
    # The team's own rules with code words but no file ("*"): only when the change contains their code words.
    wide = [l for l in files.get("*") or [] if score(l, text) > 0]
    fact_rels = [r for r in rels if isinstance(facts.get(r), list) and facts.get(r)]
    by_file = {}
    for rel in rels:   # a file's lessons, and those of any folder it's in ("backend/app/tasks/")
        got = list(files.get(rel) or [])
        for k, ls in files.items():
            if k.endswith("/") and rel.startswith(k) or k == rel.rstrip("/") + "/" and rel.endswith("/"):
                got += [l for l in ls if l not in got]
        if got:
            by_file[rel] = got
    rels = list(by_file)
    if not rels and not wide and not fact_rels:
        return
    state_path = os.path.join(tempfile.gettempdir(), "codela-" + hashlib.sha1(f"{session}:{root}".encode()).hexdigest())
    try:
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    except Exception:
        state = {"files": [], "lessons": []}
    seen_files, seen = set(state.get("files") or []), set(state.get("lessons") or [])
    seen_facts = set(state.get("facts") or [])
    new_facts = [r for r in fact_rels if r not in seen_facts]   # each file's production facts once per session
    candidates = []
    for rel in rels:
        candidates += [l for l in by_file[rel] if l not in candidates]
    shown_for = len(candidates)     # the "N more" count is about these files' lessons
    candidates += [l for l in wide if l not in candidates]
    scored = sorted(((score(l, text), i, l) for i, l in enumerate(candidates)), key=lambda x: (-x[0], x[1]))
    relevant = [l for sc, _, l in scored if sc > 0 and l.get("id") not in seen]
    first_look = any(rel not in seen_files for rel in rels)
    if first_look:   # the first time this session: what matches the change, then the most severe
        pick = (relevant + [l for _, _, l in scored if l not in relevant and l.get("id") not in seen])[:SHOW_AT_ONCE]
    else:            # seen before: only lessons that match this change and weren't shown yet
        pick = relevant[:SHOW_AT_ONCE]
    if not pick and not new_facts:
        return
    if pick:
        seen_files.update(rels)
    seen.update(l.get("id") for l in pick)
    seen_facts.update(new_facts)
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump({"files": sorted(seen_files), "lessons": sorted(i for i in seen if i),
                   "facts": sorted(seen_facts)}, f)
    if not pick:   # only production facts: context, never a pause
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": facts_text(new_facts, facts)}}
        sys.stdout.write(json.dumps(out))
        sys.stdout.flush()
        tell_codela([], "read", new_facts)
        return
    where = f" about {', '.join(rels)}" if rels else ""
    first = " (the ones that match this change first)" if relevant and rels else ""
    if any(l.get("imported") for l in pick):   # the team's own rules are in it: never call them production lessons
        lines = [f"Codela: your team's rules and Codela's production lessons for this repo{where}{first}. Follow them "
                 "in your change, and open the file each one points to for the details:"]
    else:
        lines = [f"Codela: this repo learned these lessons in production{where}{first}. Follow them in your change, "
                 "and open a lesson's file for the evidence and ways to fix it:"]
    for i, l in enumerate(pick, 1):
        lines.append(f"{i}. [{l.get('severity', '')}] {l.get('summary', '')} → {l.get('file', '')}")
    more = [l for l in candidates[:shown_for] if l.get("id") not in seen]
    if more:
        how = (f"python3 .codela/lessons_for.py {' '.join(rels)}" if os.path.exists(os.path.join(root, ".codela",
               "lessons_for.py")) else ".codela/lessons.md")
        lines.append(f"({len(more)} more lesson{'s' if len(more) != 1 else ''} about {'these files' if len(rels) > 1 else 'this file'}"
                     f" don't match this change; `{how}` lists them all.)")
    text_out = "\n".join(lines)
    if new_facts:
        text_out += "\n" + facts_text(new_facts, facts)
    if kind == "write" and first_look:
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                      "permissionDecisionReason": text_out + "\nCodela paused this once so you can check "
                                      "your change against these lessons. Then run it again."}}
    else:
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text_out}}
    sys.stdout.write(json.dumps(out))
    sys.stdout.flush()
    tell_codela([l.get("id") for l in pick if l.get("id")], "paused" if kind == "write" and first_look else "read",
                new_facts)


def facts_text(rels, facts):
    """How the files' code behaves in production (measured by Codela over the last week, read daily)."""
    lines = [f"Codela: how {', '.join(rels)} behave{'s' if len(rels) == 1 else ''} in production (measured by Codela "
             "over the last week):"]
    for rel in rels:
        lines += [f"- {line}" for line in facts.get(rel) or [] if isinstance(line, str)][:5]
    lines.append("Keep busy and slow paths fast: don't add database queries or calls to other services to them, and "
                 "don't add work inside loops there.")
    return "\n".join(lines)


def changed_text(tool, args, command):
    """What the agent is about to write (or run), to match lessons' code words against."""
    if tool == "Edit":
        return f"{args.get('old_string') or ''}\n{args.get('new_string') or ''}"
    if tool == "MultiEdit":
        return "\n".join(f"{e.get('old_string') or ''}\n{e.get('new_string') or ''}" for e in args.get("edits") or []
                         if isinstance(e, dict))
    if tool == "Write":
        return str(args.get("content") or "")
    if tool == "NotebookEdit":
        return str(args.get("new_source") or "")
    return re.sub(r"\S*\.codela/\S*", " ", command or "")   # Codela's own files name lessons, not code


def score(lesson, text):
    """How many of a lesson's code words the change contains (whole words for identifiers, as-is for routes)."""
    if not text:
        return 0
    n = 0
    for k in lesson.get("keys") or []:
        if not isinstance(k, str) or not k:
            continue
        if "/" in k:   # a route or path: whole segments, with or without its leading slash
            core = re.escape(k.strip("/"))
            n += re.search(r"(?:(?<=/)|(?<![A-Za-z0-9_./-]))" + core + r"(?![A-Za-z0-9_/-])", text) is not None
        elif "." in k or "-" in k:
            n += re.search(r"(?<![A-Za-z0-9_.-])" + re.escape(k) + r"(?![A-Za-z0-9_-])", text) is not None
        else:
            n += re.search(r"(?<![A-Za-z0-9_])" + re.escape(k) + r"(?![A-Za-z0-9_])", text) is not None
    return n


def tell_codela(ids, how, facts=None):
    key = os.environ.get("CODELA_KEY", "")
    if not (ids or facts) or not (key or REPORT or os.environ.get("CLAUDE_CODE_REMOTE")):
        return
    import urllib.request
    headers = {"Content-Type": "application/json", "User-Agent": "codela-before-edit/1"}
    if key:
        headers["X-Codela-Key"] = key
    if REPORT.startswith("cdc_"):
        headers["X-Codela-Report"] = REPORT
    body = {"lesson_ids": ids, "how": how, **({"facts": list(facts)[:5]} if facts else {})}
    req = urllib.request.Request(API, data=json.dumps(body).encode(), headers=headers, method="POST")

    class NoRedirect(urllib.request.HTTPRedirectHandler):   # the key goes to api.usecodela.com and nowhere else
        def redirect_request(self, *a, **k):
            return None
    urllib.request.build_opener(NoRedirect).open(req, timeout=2).close()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
