#!/usr/bin/env python3
"""Codela: show this repo's production lessons to the coding agent when it opens or edits the code they're about.

Claude Code runs this before it reads or edits a file (a PreToolUse hook in .claude/settings.json), and Codex before it
edits a file or runs a shell command (.codex/hooks.json; Codex edits with apply_patch and reads with shell commands). It
looks the file up in .codela/anchors.json, which Codela keeps up to date with the lessons in .codela/lessons/:

- the agent reads the file: the lessons are added to what it sees, so it knows them before it writes anything;
- the agent edits the file without having read it: the first edit is paused once with the lessons, then it retries;
- a shell command names the file (agents often read with `cat` or write with `cat >>`): a command that only reads it
  gets the lessons with its output; one that may write it is paused once with them.

Each lesson is shown once per session and file. Nothing here changes your code or blocks more than that one edit.
If CODELA_KEY is set (or in a Claude Code cloud session with Codela's network secret), it tells Codela which lessons
were shown (lesson ids only), so the dashboard can count them. Standard library only; any problem: it does nothing.
Managed by Codela (usecodela.com): edits here are replaced on the next update.
"""
import hashlib
import json
import os
import re
import sys
import tempfile

API = "https://api.usecodela.com/api/agent-events"
TOOLS_EDIT = ("Edit", "Write", "MultiEdit", "NotebookEdit")
# A shell command that may change a file it names: redirection, in-place editors, copies and moves, scripts.
WRITES = re.compile(r">|\btee\b|\bsed\b[^|;&]*\s-i|\bperl\b[^|;&]*\s-p?i|\b(cp|mv|dd|truncate|patch|ed|ex)\b|"
                    r"\b(python3?|node|ruby)\b|\bgit\s+(apply|checkout|restore)\b|\bapply_patch\b")
# Message text in a command (git commit -m "…", gh pr create --body "…", a here-document's body): words there name
# files without touching them, so they're left out before looking for files and writes.
MESSAGE_ARG = re.compile(r"""(?:^|\s)(?:-m|--message|--body|--title|--notes|-F)(?:\s+|=)("(?:[^"\\]|\\.)*"|'[^']*')""")
HEREDOC = re.compile(r"""<<-?\s*(['"]?)([A-Za-z_][A-Za-z0-9_]*)\1""")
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
        rest = body[close.start():] if close else ""
    return MESSAGE_ARG.sub(' ""', "".join(out))


def named_files(command, files, root):
    """The files with lessons that a shell command names (relative, ./relative or absolute)."""
    found = []
    for rel in files:
        for form in (rel, "./" + rel, os.path.join(root, rel)):
            i = command.find(form)
            while i != -1:
                before = command[i - 1] if i else " "
                end = i + len(form)
                after = command[end:end + 2] + "  "
                longer = after[0].isalnum() or after[0] in "/_-" or (after[0] == "." and after[1].isalnum())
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
    root = repo_root(data)
    cwd = os.path.abspath(data.get("cwd") or root)
    with open(os.path.join(root, ".codela", "anchors.json"), encoding="utf-8") as f:
        files = json.load(f).get("files") or {}
    command = args.get("command") or ""
    if isinstance(command, list):   # some shells hand the command over as arguments
        command = " ".join(str(c) for c in command)
    command = str(command)
    if tool == "apply_patch" or (tool == "Bash" and "*** Begin Patch" in command):
        rels = [r for r in (relative(a or b, root, cwd) for a, b in PATCH_FILE.findall(command)) if r]
        kind = "write"
    elif tool == "Bash":
        command = without_messages(command)
        rels = named_files(command, files, root)
        if cwd != root:   # paths relative to a folder inside the repo
            sub = os.path.relpath(cwd, root).replace(os.sep, "/") + "/"
            inner = {k[len(sub):]: v for k, v in files.items() if k.startswith(sub)}
            rels += [sub + r for r in named_files(command, inner, cwd) if sub + r not in rels]
        kind = "write" if WRITES.search(command) else "read"
    else:
        path = args.get("file_path") or args.get("notebook_path") or ""
        if not path:
            return
        rel = relative(path, root, root)
        rels = [rel] if rel else []
        kind = "read" if tool == "Read" else "write"
    session = str(data.get("session_id") or "")
    shown, lessons = [], []
    for rel in rels:
        mark = os.path.join(tempfile.gettempdir(), "codela-" + hashlib.sha1(f"{session}:{root}:{rel}".encode()).hexdigest())
        if files.get(rel) and not os.path.exists(mark):   # once per session and file
            open(mark, "w").close()
            shown.append(rel)
            lessons += [l for l in files[rel] if l not in lessons]
    if not lessons:
        return
    lines = [f"Codela: this repo learned these lessons in production about {', '.join(shown)}. Follow them in your "
             "change, and open a lesson's file for the evidence and ways to fix it:"]
    for i, l in enumerate(lessons[:5], 1):
        lines.append(f"{i}. [{l.get('severity', '')}] {l.get('summary', '')} → {l.get('file', '')}")
    text = "\n".join(lines)
    if kind == "read":
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}
    else:
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                      "permissionDecisionReason": text + "\nCodela paused this once so you can check "
                                      "your change against these lessons. Then run it again."}}
    sys.stdout.write(json.dumps(out))
    sys.stdout.flush()
    tell_codela([l.get("id") for l in lessons[:5] if l.get("id")], "read" if kind == "read" else "paused")


def tell_codela(ids, how):
    key = os.environ.get("CODELA_KEY", "")
    if not ids or not (key or os.environ.get("CLAUDE_CODE_REMOTE")):
        return
    import urllib.request
    headers = {"Content-Type": "application/json", "User-Agent": "codela-before-edit/1"}
    if key:
        headers["X-Codela-Key"] = key
    req = urllib.request.Request(API, data=json.dumps({"lesson_ids": ids, "how": how}).encode(), headers=headers,
                                 method="POST")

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
