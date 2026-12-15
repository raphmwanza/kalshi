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

When a person sends a request (UserPromptSubmit, Claude Code and Codex), it briefs the agent before any file is
opened: the few lessons whose plain names (`topics`) or code words the request mentions, or that are about a file it
names; how the pages it mentions behave in production; and, once per session, how the repo's latest changes did.
Nothing is said when nothing matches. At most every few minutes (LIVE_EVERY_S) it also asks Codela, with the repo's
report token and a short timeout (LIVE_TIMEOUT), for the repo's open production problems, and tells the agent about the
ones this copy of the repo doesn't have yet (a session already open, or a copy not pulled): once per session each, and
`python3 .codela/lessons_for.py --fix <id>` prints the task when the person wants it fixed. No network, no answer in
time, anything odd: nothing is said.
The briefing comes before any file is opened, so at the agent's first code write after it the briefed lessons come back
in one line each (as context, never a pause; each once per session, none already shown in full at a read or an edit).

When the agent is about to finish (Stop, Claude Code and Codex), seeing a lesson isn't checking a change against it: if
it changed production code in this session, the lessons it was shown, listed or briefed that are about a changed file
(or were briefed) and have a check question (`check` in anchors.json) are put to it once, at most STOP_AT_ONCE, most
severe first: answer each from your diff, fix what's a no. Once per session; never while it's already finishing
because of a Stop hook (stop_hook_active), never for tests or docs only. It decides from this session's state and git
alone (no network); like every showing, the lesson ids asked about are then counted.

A file can have many lessons; the hook shows the few (SHOW_AT_ONCE) whose code words (`keys` in anchors.json) appear in
what's being changed, then the most severe, and says how many more there are. When the agent first reads a file, its
other lessons follow in one short line each (LIST_AT_MOST in all), since a read has no change to match. A lesson that
matches a later edit is still shown then in full, even if the file was read earlier. Each lesson is shown once per
session. Nothing here changes your
code or blocks more than one edit per file.
A new file (or one no lesson is about) has no lessons of its own, yet new code often repeats a mistake made elsewhere:
when the agent writes code there, the lessons about other files whose code words it uses (SHOW_RELATED at most) are
added as context, never a pause.
It tells Codela which lessons were shown (lesson ids only), so the dashboard can count them, with the repo's write-only
report token from anchors.json (it can only count; CODELA_KEY works too). Standard library only; any problem: it does
nothing.
Managed by Codela (usecodela.com): edits here are replaced on the next update.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

API = "https://api.usecodela.com/api/agent-events"
REPORT = ""          # the repo's report token, read from anchors.json (counts lessons, reads its open problems)
FACTS_AS_OF = ""     # the day the production facts' week ends ("Dec 9"), read from anchors.json
SHOW_AT_ONCE = 3
# When a file is first read, its other lessons are listed one short line each (at most LIST_AT_MOST lessons in all,
# anchors.json's MAX_PER_FILE): a read has no change to match, so severity alone picked the SHOW_AT_ONCE, and a
# low-severity lesson about exactly what the agent was about to do was never shown (eval round 36, Dec 2026).
LIST_AT_MOST = 15
SHORT_CHARS = 160    # a listed lesson's rule, cut at a word past this
SHOW_RELATED = 2     # lessons about other files shown for new code that uses their code words
BRIEF_AT_ONCE = 3       # lessons in the task-start briefing
BRIEF_FACTS = 3         # production fact lines in it
STOP_AT_ONCE = 3        # lessons' check questions put to the agent before it finishes
LIVE_API = "https://api.usecodela.com/api/agent/open-problems"
LIVE_EVERY_S = 300      # ask Codela for open production problems at most this often per session
LIVE_TIMEOUT = 1.5      # …and never wait longer than this for it (the person is waiting for their reply)
TASK_ID = re.compile(r"^[0-9a-f]{8}$")
# Words that say nothing about which part of the product a request is about.
STOP = set("""a an the and or but if then else when while of to in on at by for with from into onto over under as is are
was were be been being it its this that these those there here we you they i he she them our your their my me us do does
did done doing not no yes can could should would will just only also very more most less least than so such any all
each every some many much few other same own new old why what which who how where make made get got set put use used
using via per one two three first last next before after again once dont isnt cant wont im ive lets let okay ok please
thanks fix fixed fixing add added change changed code file files app py ts js tsx src lib true false none null self def
return class import way thing things think explain simply talk see look need want like sure right now still today""".split())
# One of these alone names no part of the product: a one-word topic made of it never matches on its own.
GENERIC = set("""database error errors performance perf api code app server data test tests request requests page pages
bug bugs feature features job jobs email emails service services user users slow fast speed latency issue issues problem
problems web site frontend backend ui""".split())
TOOLS_EDIT = ("Edit", "Write", "MultiEdit", "NotebookEdit")
# Not production code: tests, docs, and the agents' and Codela's own files. New code there gets no lessons from elsewhere
# (it would also use up the once-per-session showing before the real code is written).
NOT_CODE = re.compile(r"(?:^|/)(?:\.codela|\.claude|\.codex|\.agents|\.cursor|\.github|docs?|tests?|__tests__|spec)/"
                      r"|(?:^|/)test_[^/]*$|_test\.[a-z]+$|\.(?:test|spec)\.[a-z]+$|\.(?:md|mdx|rst)$", re.I)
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
# Pause only when the change clearly does what a lesson is about: it contains one of the lesson's specific code words
# (`strong_hits`). Replaying Codela's own last 80 changes (Dec 2026), the old rule paused on 203 file edits, half of them
# with no lesson matching the change; this one pauses on 40, about 8 in 10 of them relevant (a hand check of samples).
STRONG_MIN_LEN = 6        # "start", "own", "regression"… say nothing
STRONG_MAX_LESSONS = 2    # a code word in many lessons' keys says little about any one of them
STRONG_MAX_FILES = 4      # used in more code files than this (git grep): touching it says little either
CODE_SHAPE = re.compile(r"[_.(]|[a-z][A-Z]|^/?[\w-]+/[\w-]+|[A-Z]{3,}")   # snake_case, dotted, camelCase, a route, CONST
# A shell command writes a file it names only when the file is where its output goes or what a writing tool changes:
# a command that only mentions it (a prompt, a grep, a cat) reads it.
REDIRECT = re.compile(r"(?<![0-9&])>>?\s*(['\"]?)([^\s'\";&|)]+)\1")
WRITE_TOOL = re.compile(r"\btee\b|\bsed\b[^|;&]*\s-i|\bperl\b[^|;&]*\s-p?i|\b(cp|mv|dd|truncate|patch|ed|ex|install|rsync)\b|"
                        r"\bgit\s+(apply|checkout|restore)\b|\bapply_patch\b")
LEADING_CD = re.compile(r"""^\s*cd\s+("[^"]+"|'[^']+'|[^\s;&|]+)\s*(?:&&|;)""")
# The files a Codex patch touches: "*** Update File: path", "*** Add File: …", "*** Delete File: …", "*** Move to: …".
PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+?)\s*$|^\*\*\* Move to: (.+?)\s*$", re.M)
# Source code, for the briefing's recall at the first code write (`code_written`): not config, data or text.
_EXT = r"py|pyi|ipynb|ts|tsx|js|jsx|mjs|cjs|vue|svelte|go|rb|java|kt|kts|scala|rs|php|cs|swift|c|h|cc|cpp|hpp|m|mm|ex|exs|" \
       r"erl|clj|dart|lua|sql"
CODE_EXT = re.compile(rf"\.(?:{_EXT})$", re.I)
CODE_PATH = re.compile(rf"(?<![\w./~-])((?:\.{{0,2}}/)?[\w./-]*\w\.(?:{_EXT}))(?![\w.-])", re.I)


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


def writes_to(command, rel, root, cwd):
    """Whether a shell command may write `rel`: a redirection into it, a writing tool (sed -i, cp/mv, tee…) or a script
    (python -c, a here-document fed to an interpreter) in the part of the command that names it. A command that only
    mentions the file elsewhere (a prompt, an argument, output sent to another file) doesn't."""
    for m in HEREDOC.finditer(command):   # python3 - <<EOF … EOF naming the file: the script may write it
        head = SEPARATOR.split(command[:m.start()])[-1]
        if INTERPRETER.search(head) and named_files(command[m.end():], {rel: []}, root):
            return True
    for seg in segments(NOT_A_FILE.sub(" ", command)):
        if not named_files(seg, {rel: []}, root):
            continue
        for _, target in REDIRECT.findall(seg):
            if relative(target, root, cwd) == rel:
                return True
        if WRITE_TOOL.search(seg) or INTERPRETER.search(seg):
            return True
    return False


def segments(command):
    """The command's parts between &&, ||, ;, | and newlines, never splitting inside quotes (sed 's/f(x)/g(x)/' file)."""
    out, cur, quote, i = [], [], "", 0
    while i < len(command):
        c = command[i]
        if quote:
            cur.append(c)
            if c == quote:
                quote = ""
        elif c in "'\"":
            quote = c
            cur.append(c)
        elif command.startswith(("&&", "||"), i) or c in ";|\n":
            out.append("".join(cur))
            cur = []
            i += 2 if command.startswith(("&&", "||"), i) else 1
            continue
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return [x for x in out if x.strip()]


def spread(key, root, cache):
    """In how many code files the word appears (git grep; lesson files, docs and tests left out). Cached per session.
    No git, or too slow: 0, so the word still counts (a missed pause costs more than an extra one)."""
    if key in cache:
        return cache[key]
    try:
        out = subprocess.run(["git", "grep", "-l", "-F", "-e", key, "--", ".", ":!.codela", ":!*.md", ":!*.mdx"],
                             cwd=root, capture_output=True, text=True, timeout=2).stdout
        n = sum(1 for f in out.splitlines() if f and not NOT_CODE.search(f))
    except Exception:
        n = 0
    cache[key] = n
    return n


def strong_hits(lesson, text, root, lesson_count, own, cache):
    """The lesson's specific code words the change contains: long enough, shaped like code, not the edited file's own
    name, in few lessons' keys and few code files. Any → the change is about what the lesson is about."""
    hits = []
    for k in lesson.get("keys") or []:
        if not isinstance(k, str) or len(k.strip("/")) < STRONG_MIN_LEN or k in own:
            continue
        if lesson_count.get(k, 0) > STRONG_MAX_LESSONS or not CODE_SHAPE.search(k) or score({"keys": [k]}, text) <= 0:
            continue
        if spread(k, root, cache) <= STRONG_MAX_FILES:
            hits.append(k)
    return hits


def stem(w):
    for suf in ("ing", "ed", "es", "s"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def words_of(text):
    """The meaningful words of a request, a topic or a page path: lowercase, split at punctuation and camelCase,
    roughly singular ("checks" = "check"), without common words."""
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text or ""))
    return {stem(w) for w in re.split(r"[^A-Za-z0-9]+", text.lower()) if len(w) >= 3 and not w.isdigit()
            and w not in STOP}


GENERIC_STEMS = {stem(w) for w in GENERIC}


def page_words(page):
    """What a person calls a page: its path's last real segment ("GET /api/dashboard" → dashboard, "POST
    /hooks/github-app" → github), never ids, parameters or generic words. The whole path matched too loosely: "admin"
    in a request pulled in /api/admin/drill."""
    path = str(page or "").split()[-1] if page else ""
    parts = [p for p in path.split("/") if p and p[0] not in "<{:*" and not p.isdigit()]
    return {w for w in words_of(parts[-1]) if len(w) >= 5} - GENERIC_STEMS if parts else set()


def topic_score(topics, asked):
    """How strongly a request names what a lesson is about: the words of each topic it contains in full (a one-word
    topic only when that word is specific)."""
    n = 0
    for t in topics or []:
        tw = words_of(t)
        if tw and tw <= asked and not (len(tw) == 1 and next(iter(tw)) in GENERIC_STEMS):
            n += len(tw)
    return n


def brief(data, root, anchors, live=None, told=None):
    """The task-start briefing (UserPromptSubmit): what this repo learned in production about what's being asked, after
    any open production problems this copy of the repo doesn't have yet (`live`, from live_problems)."""
    prompt = str(data.get("prompt") or "")
    files = anchors.get("files") or {}
    facts = anchors.get("facts") if isinstance(anchors.get("facts"), dict) else {}
    session = str(data.get("session_id") or "")
    state_path = os.path.join(tempfile.gettempdir(),
                              "codela-brief-" + hashlib.sha1(f"{session}:{root}".encode()).hexdigest())
    try:
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    except Exception:
        state = {}
    seen, seen_facts = set(state.get("lessons") or []), set(state.get("facts") or [])
    asked = words_of(prompt)
    named = named_files(prompt, files, root)
    lessons = {}
    for rel, ls in files.items():
        for l in ls:
            if isinstance(l, dict) and l.get("id") and l["id"] not in lessons:
                lessons[l["id"]] = (l, set())
            if isinstance(l, dict) and l.get("id"):
                lessons[l["id"]][1].add(rel)
    order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    scored = []
    for lid, (l, where) in lessons.items():
        if lid in seen:
            continue
        sc = 2 * topic_score(l.get("topics"), asked) + 2 * score(l, prompt) + 3 * bool(where & set(named))
        if sc > 0:
            scored.append((-sc, order.get(l.get("severity"), 4), lid, l))
    pick = [l for *_, l in sorted(scored)[:BRIEF_AT_ONCE]]
    lines_facts, fact_files = [], []
    for rel, lines in sorted(facts.items()):
        for line in lines if isinstance(lines, list) else []:
            m = re.search(r"`([^`]+)`", line if isinstance(line, str) else "")
            key = f"{rel}:{m.group(1) if m else ''}"
            hit = rel in named or bool(page_words(m.group(1) if m else "") & asked)
            if hit and key not in seen_facts and len(lines_facts) < BRIEF_FACTS:
                lines_facts.append(f"- {line} ({rel})")
                seen_facts.add(key)
                fact_files.append(rel)
    recent = anchors.get("recent") if isinstance(anchors.get("recent"), dict) and not state.get("recent") else None
    recent_line = recent_text(recent) if recent else ""
    if not pick and not lines_facts and not recent_line and not live:
        return
    out = ["Codela, this repo's production memory, before you start:"] + list(live or [])
    if pick:
        out.append("Lessons this repo learned in production about what's being asked (follow them; open a lesson's file "
                   "for the evidence and ways to fix it):")
        out += [f"{i}. [{l.get('severity', '')}] {l.get('summary', '')} → {l.get('file', '')}"
                for i, l in enumerate(pick, 1)]
    if lines_facts:
        out.append(f"How that code behaves in production (measured by Codela {facts_when()}):")
        out += lines_facts
    if recent_line:
        out.append(recent_line)
    order = [i for i in state.get("order") or [] if isinstance(i, str)]
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump({"lessons": sorted(seen | {l.get("id") for l in pick if l.get("id")}),
                   "facts": sorted(seen_facts), "recent": bool(state.get("recent") or recent_line),
                   # briefed in this order, and which were recalled at a first code write (recall)
                   "order": order + [l["id"] for l in pick if l.get("id") and l["id"] not in order],
                   "recalled": [i for i in state.get("recalled") or [] if isinstance(i, str)]}, f)
    sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                        "additionalContext": "\n".join(out)}}))
    sys.stdout.flush()
    tell_codela([l.get("id") for l in pick if l.get("id")], "brief", sorted(set(fact_files)), told)


def recall(session, roots, anchors, wrote_code, shown_now):
    """(context text, lesson ids): at the first code write after a briefing, the briefed lessons again, one line each.
    The briefing comes before any file is opened, and by the time the agent writes code it has forgotten it: in eval
    round 36 (#417) the briefing listed "page calls: the median of the newest requests, never a mean; never the fire
    drill's page" second, the agent then wrote a new file with a mean and the drill page, twice, and no reminder in
    between brought it back (its code words weren't in the new code). Each briefed lesson is recalled once per session,
    never one already shown in full at a read or an edit; one that a later change matches still comes up in full then."""
    if not wrote_code:
        return "", []
    for root in roots:
        path = os.path.join(tempfile.gettempdir(),
                            "codela-brief-" + hashlib.sha1(f"{session}:{root}".encode()).hexdigest())
        try:
            with open(path, encoding="utf-8") as f:
                state = json.load(f)
        except Exception:
            continue
        done = set(state.get("recalled") or [])
        try:   # shown in full by a read or an edit in this copy of the repo
            with open(os.path.join(tempfile.gettempdir(), "codela-" + hashlib.sha1(
                    f"{session}:{roots[0]}".encode()).hexdigest()), encoding="utf-8") as f:
                done |= set(json.load(f).get("lessons") or [])
        except Exception:
            pass
        order = [i for i in state.get("order") or [] if isinstance(i, str)]
        due = [i for i in order if i not in done and i not in shown_now]
        if not due:
            return "", []
        state["recalled"] = sorted(set(state.get("recalled") or []) | set(due))   # once, also those past the cap
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f)
        by_id = {l["id"]: l for ls in (anchors.get("files") or {}).values() for l in ls
                 if isinstance(l, dict) and l.get("id")}
        pick = [by_id[i] for i in due[-BRIEF_AT_ONCE:] if i in by_id]   # the newest briefing's
        if not pick:
            return "", []
        return "\n".join(["Codela: before you write this, remember from the start of this task (check your change "
                          "against them; the lesson's file has the details):"] +
                         [f"- [{l.get('severity', '')}] {short(l.get('summary', ''))} → {l.get('file', '')}"
                          for l in pick]), [l["id"] for l in pick]
    return "", []


def done_path(session):
    return os.path.join(tempfile.gettempdir(), "codela-done-" + hashlib.sha1(session.encode()).hexdigest())


def read_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except Exception:
        return {}


def note_done(session, root=None, written=(), related=()):
    """What this session did, for the check before it finishes (`finish`): when it started (`since`), the production code
    files it wrote in each copy of the repo (`written`), and the lessons about other files shown because code it wrote
    uses what they're about (`related`). Written only when something is new."""
    path = done_path(session)
    state = read_state(path)
    changed = False
    if not isinstance(state.get("since"), (int, float)):
        state["since"], changed = time.time(), True
    if written and root:
        have = state.setdefault("written", {}).setdefault(root, [])
        for rel in written:
            if rel not in have:
                have.append(rel)
                changed = True
    for i in related:
        if i not in (state.get("related") or []):
            state["related"] = list(state.get("related") or []) + [i]
            changed = True
    if changed:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f)


def git_changed(root, since):
    """Code files changed in this copy of the repo since the session started, by git: changed against the last commit
    (staged or not) and new untracked files, modified after `since` (a change the person left before the session isn't
    the agent's). A fallback for writes the hook didn't see; no git: none."""
    if not isinstance(since, (int, float)):
        return []
    out = []
    for args in (["diff", "--name-only", "--relative", "HEAD"], ["ls-files", "--others", "--exclude-standard"]):
        try:
            r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=3)
        except Exception:
            continue
        out += [x.strip() for x in r.stdout.splitlines()[:2000] if x.strip()] if r.returncode == 0 else []
    keep = []
    for rel in out:
        if rel in keep or not CODE_EXT.search(rel) or NOT_CODE.search(rel):
            continue
        try:
            if os.path.getmtime(os.path.join(root, rel)) >= since - 1:
                keep.append(rel)
        except OSError:
            pass   # deleted: nothing to check in it
    return keep


def finish(data):
    """Stop: before the agent finishes, put to it once the check questions of the lessons it saw in this session that
    are about the production code it changed (or were in the task-start briefing), at most STOP_AT_ONCE, most severe
    first. In eval round 36 (#417) the agent was briefed on "page calls: the median of the newest requests, never a
    mean; never the fire drill's page", reminded at its first code write, and still wrote a mean and listed the drill's
    page, twice: seeing a lesson isn't checking a change against it. The stop is blocked once with the questions; a
    Stop that comes from that (stop_hook_active) or a later one in the session finishes as asked."""
    global REPORT
    if data.get("stop_hook_active"):
        return
    session = str(data.get("session_id") or "")
    path = done_path(session)
    state = read_state(path)
    asked = set(state.get("asked") or [])
    written = state.get("written") if isinstance(state.get("written"), dict) else {}
    related = set(state.get("related") or [])
    project = repo_root(data)
    order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    found, report = {}, ""
    roots = list(dict.fromkeys([project] + [r for r in written if isinstance(r, str)]))
    seen, brief_ids = set(), set()   # shown or listed at a read or an edit, and briefed, in any copy of the repo
    for root in roots:               # (the briefing is kept under the project, an edit under the copy it was in)
        key = hashlib.sha1(f"{session}:{root}".encode()).hexdigest()
        edit = read_state(os.path.join(tempfile.gettempdir(), "codela-" + key))
        briefed = read_state(os.path.join(tempfile.gettempdir(), "codela-brief-" + key))
        seen |= set(edit.get("lessons") or []) | set(edit.get("listed") or [])
        brief_ids |= set(briefed.get("order") or []) | set(briefed.get("lessons") or [])
    if not (seen | brief_ids) - asked:
        return                       # nothing (new) was shown in this session: nothing to ask, no git to run
    for root in roots:
        anchors = read_state(os.path.join(root, ".codela", "anchors.json"))
        files = anchors.get("files") if isinstance(anchors.get("files"), dict) else {}
        if not any(isinstance(l, dict) and l.get("check") for ls in files.values() if isinstance(ls, list) for l in ls):
            continue                 # no lesson here has a check question yet
        changed = {r for r in (written.get(root) or []) + git_changed(root, state.get("since"))
                   if isinstance(r, str) and CODE_EXT.search(r) and not NOT_CODE.search(r)}
        if not changed:
            continue
        about = {}   # lesson id -> (lesson, is it about a changed file)
        for rel, ls in files.items():
            if rel == "*" or not isinstance(ls, list):
                continue
            hit = any(c == rel or (rel.endswith("/") and c.startswith(rel)) for c in changed)
            for l in ls:
                if isinstance(l, dict) and l.get("id") and not l.get("imported"):
                    prev = about.get(l["id"])
                    about[l["id"]] = (l, hit or bool(prev and prev[1]))
        for lid, (l, hit) in about.items():
            q = l.get("check")
            if not isinstance(q, str) or not q.strip() or lid in asked or lid in found:
                continue
            if lid in brief_ids or (lid in seen and (hit or lid in related)):
                found[lid] = (order.get(l.get("severity"), 4), len(found), l)
                if not report and isinstance(anchors.get("report"), str):
                    report = anchors["report"]
    if not found:
        return
    pick = [l for *_, l in sorted(found.values(), key=lambda x: x[:2])][:STOP_AT_ONCE]
    state["asked"] = sorted(asked | set(found))   # once each, also those past the cap: the agent finishes next time
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    lines = ["Codela: before you finish, check your change against these lessons from this repo's production history. "
             "Answer each from your diff; if any answer is no, fix it first (one that isn't about your change: say so "
             "in a line and finish):"]
    lines += [f"{i}. {' '.join(l['check'].split())[:300]} → {l.get('file', '')}" for i, l in enumerate(pick, 1)]
    sys.stdout.write(json.dumps({"decision": "block", "reason": "\n".join(lines)}))
    sys.stdout.flush()
    REPORT = report
    tell_codela([l["id"] for l in pick], "check")


def code_written(tool, patch, command, written, root, cwd):
    """The production code files this tool call writes: an edit's or patch's files, or the code files a shell command
    writes (a redirection, a writing tool or a script in the part that names it, `writes_to`). Never tests, docs or the
    agents' and Codela's own files (NOT_CODE)."""
    if tool in TOOLS_EDIT or patch:
        rels = written
    elif tool == "Bash" and WRITES.search(command):
        rels = [r for r in {relative(p, root, cwd) for p in CODE_PATH.findall(command)} if r
                and writes_to(command, r, root, cwd)]
    else:
        return []
    return [r for r in rels if r and CODE_EXT.search(r) and not NOT_CODE.search(r)]


def within(fn, seconds):
    """fn()'s result, or None when it raises or takes longer than `seconds`: the person's prompt never waits longer."""
    box = []

    def run():
        try:
            box.append(fn())
        except Exception:
            pass
    t = threading.Thread(target=run, daemon=True)   # a daemon: left behind, it dies with this process
    t.start()
    t.join(max(0.0, seconds))
    return box[0] if box else None


def local_problems(root):
    """The open production problems this copy of the repo already has: .codela/fixes/<id>.md files and the ones
    .codela/lessons.md lists (which the agent loaded when the session started)."""
    ids = set()
    try:
        ids |= {f[:-3] for f in os.listdir(os.path.join(root, ".codela", "fixes")) if TASK_ID.match(f[:-3])
                and f.endswith(".md")}
    except Exception:
        pass
    try:
        with open(os.path.join(root, ".codela", "lessons.md"), encoding="utf-8") as f:
            ids |= set(re.findall(r"\.codela/fixes/([0-9a-f]{8})\.md", f.read()))
    except Exception:
        pass
    return ids


def fetch_problems():
    """The repo's open production problems from Codela (GET, the repo's report token, no redirects followed)."""
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):   # the token goes to api.usecodela.com and nowhere else
        def redirect_request(self, *a, **k):
            return None
    req = urllib.request.Request(LIVE_API, headers={"X-Codela-Report": REPORT, "Accept": "application/json",
                                                    "User-Agent": "codela-before-edit/1"})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=LIVE_TIMEOUT) as r:
        return json.loads(r.read(200000).decode() or "{}")


def live_problems(data, root, started):
    """(lines for the briefing, ids told): open production problems Codela found that this copy of the repo doesn't have
    yet. Asked at most every LIVE_EVERY_S per session, within LIVE_TIMEOUT; each problem told once per session. An agent
    session started before Codela wrote the problem into the repo (or in a copy nobody pulled) never heard of it: the
    owner got Codela's email about a new problem one night and their open Claude Code session said nothing (Dec 2026)."""
    if not REPORT.startswith("cdc_"):
        return [], []
    session = str(data.get("session_id") or "")
    state_path = os.path.join(tempfile.gettempdir(),
                              "codela-live-" + hashlib.sha1(f"{session}:{root}".encode()).hexdigest())
    try:
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    except Exception:
        state = {}
    if not isinstance(state.get("local"), list):   # what this session's copy had when it started: later pulls don't
        state["local"] = sorted(local_problems(root))   # put a problem in front of an agent that already loaded the files
    now = time.time()
    try:
        due = now - float(state.get("asked") or 0) >= LIVE_EVERY_S
    except Exception:
        due = True
    if due:
        state["asked"] = now   # saved before asking: a slow or unreachable Codela is tried once per LIVE_EVERY_S at most
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    if not due:
        return [], []
    reply = within(fetch_problems, LIVE_TIMEOUT - (time.time() - started))
    problems = reply.get("problems") if isinstance(reply, dict) else None
    if not isinstance(problems, list):
        return [], []
    known = set(state["local"]) | set(state.get("told") or [])
    new = [p for p in problems[:6] if isinstance(p, dict) and isinstance(p.get("id"), str) and TASK_ID.match(p["id"])
           and p["id"] not in known and isinstance(p.get("line"), str) and p["line"].strip()]
    if not new:
        return [], []
    state["told"] = sorted(set(state.get("told") or []) | {p["id"] for p in new})
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    one = len(new) == 1
    lines = [f"Codela found {'a new production problem' if one else f'{len(new)} new production problems'} in this "
             "repo since this copy of it was last updated (not in .codela/lessons.md here yet):"]
    for p in new:
        what = " ".join(p["line"].split())[:300]
        lines.append(f"- {what} (Codela task {p['id']}" + (", not confirmed yet" if p.get("kind") == "look" else "") + ")")
    how = (f"`python3 .codela/lessons_for.py --fix {new[0]['id'] if one else '<id>'}` prints the full task"
           if os.path.exists(os.path.join(root, ".codela", "lessons_for.py"))
           else "`git pull` brings the full task into .codela/fixes/<id>.md")
    lines.append(f"Whatever the person asks, tell them about {'it' if one else 'them'} in a line or two at the start of "
                 "your reply, then do what they asked. Say it once, not in every reply. Fix one only when they ask (and "
                 f"one not confirmed yet: look into it first, and change no code until they agree): {how}.")
    return lines, [p["id"] for p in new]


RECENT_WORDS = {"fine": "fine", "together_fine": "fine (checked together with changes that went live minutes apart)",
                "not_judged": "not judged (another change went live too close to it)",
                "not_caused": "production got worse around then, but not because of it",
                "together_worse": "got worse, checked together with changes that went live minutes apart",
                "worse": "got worse"}
FIX_WORDS = {"open": "fix not merged yet", "fixing": "fix merged, waiting for the next deploy to check it",
             "better": "fix shipped, partly recovered", "still_worse": "fix shipped, still worse",
             "recovered": "fixed, production recovered", "needs_data": "fix shipped, not enough traffic to check yet"}


def recent_text(recent):
    """How the latest changes did, in a line or a few: counts, then each one that got worse."""
    items = [i for i in recent.get("items") or [] if isinstance(i, dict) and i.get("verdict") in RECENT_WORDS]
    if not items:
        return ""
    fine = sum(i["verdict"] in ("fine", "together_fine") for i in items)
    worse = [i for i in items if i["verdict"] in ("worse", "together_worse")]
    counts = [f"{fine} fine"] + [f"{n} {w}" for n, w in (
        (len(worse), "got worse"), (sum(i["verdict"] == "not_caused" for i in items), "looked worse, not because of the change"),
        (sum(i["verdict"] == "not_judged" for i in items), "not judged")) if n]
    lines = [f"How the latest {len(items)} changes did in production (Codela checks each deploy; newest went live "
             f"{str(recent.get('newest') or '').replace('T', ' ')} UTC): {', '.join(counts)}."]
    for i in worse[:3]:
        fix = i.get("fix") if isinstance(i.get("fix"), dict) else {}
        bits = [f"`{str(i.get('sha', ''))[:7]}` {RECENT_WORDS[i['verdict']]}"]
        if i.get("lesson"):
            bits.append(f"lesson {i['lesson']}")
        if fix.get("status") in FIX_WORDS:
            bits.append(FIX_WORDS[fix["status"]] + (f" (#{int(fix['pr'])})" if isinstance(fix.get("pr"), int) else ""))
        lines.append("- " + "; ".join(bits) + ".")
    return "\n".join(lines)


def main():
    global REPORT, FACTS_AS_OF
    started = time.time()
    data = json.load(sys.stdin)
    event = data.get("hook_event_name") or ""
    if event == "Stop":
        finish(data)
        return
    if event == "UserPromptSubmit":
        try:
            note_done(str(data.get("session_id") or ""))   # the session's start, for the check before it finishes
        except Exception:
            pass
        root = repo_root(data)
        with open(os.path.join(root, ".codela", "anchors.json"), encoding="utf-8") as f:
            anchors = json.load(f)
        REPORT = anchors.get("report") if isinstance(anchors.get("report"), str) else ""
        FACTS_AS_OF = anchors.get("facts_as_of") if isinstance(anchors.get("facts_as_of"), str) else ""
        try:
            live, told = live_problems(data, root, started)
        except Exception:
            live, told = [], []
        brief(data, root, anchors, live, told)
        return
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
    with open(os.path.join(root, ".codela", "anchors.json"), encoding="utf-8") as f:
        anchors = json.load(f)
    files = anchors.get("files") or {}
    facts = anchors.get("facts") if isinstance(anchors.get("facts"), dict) else {}
    REPORT = anchors.get("report") if isinstance(anchors.get("report"), str) else ""
    FACTS_AS_OF = anchors.get("facts_as_of") if isinstance(anchors.get("facts_as_of"), str) else ""
    named_in = {**files, **{k: [] for k in facts if k not in files}}   # files with lessons or production facts
    patch = tool == "apply_patch" or (tool == "Bash" and "*** Begin Patch" in command)
    if patch:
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
        kind = "write" if WRITES.search(command) and any(writes_to(command, r, root, cwd) for r in rels) else "read"
    else:
        path = args.get("file_path") or args.get("notebook_path") or ""
        if not path:
            return
        rel = relative(path, root, cwd)
        rels = [rel] if rel else []
        kind = "read" if tool == "Read" else "write"
    session = str(data.get("session_id") or "")
    text = changed_text(tool, args, command)
    written = rels if kind == "write" and (tool in TOOLS_EDIT or patch) else []   # the files the edit or patch writes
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
    # New code, or a file no lesson is about: the lessons about other files whose code words it uses. Before this, a new
    # file got nothing, and new code repeated known mistakes (memory-engine evaluation, Dec 2026: writing
    # app/deploy_bursts.py and app/github_redeliver.py showed no lesson).
    related = elsewhere(files, text, written) if written and not rels else []
    wrote_code = code_written(tool, patch, command, written, root, cwd)
    try:   # what this session changed, for the check before it finishes (finish)
        note_done(session, root, wrote_code)
    except Exception:
        pass

    def recalled(shown_now=()):   # the briefing's lessons at the first code write after it (context, never a pause)
        return recall(session, list(dict.fromkeys([root, project])), anchors, wrote_code, set(shown_now))
    if not rels and not wide and not fact_rels and not related:
        return say("", [], "read", [], recalled())
    state_path = os.path.join(tempfile.gettempdir(), "codela-" + hashlib.sha1(f"{session}:{root}".encode()).hexdigest())
    try:
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    except Exception:
        state = {"files": [], "lessons": []}
    seen_files, seen = set(state.get("files") or []), set(state.get("lessons") or [])
    listed_before = set(state.get("listed") or [])   # listed in one line on a read: shown in full when a change matches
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
        pick = (relevant + [l for _, _, l in scored if l not in relevant and l.get("id") not in seen
                            and l.get("id") not in listed_before])[:SHOW_AT_ONCE]   # listed: a match brings it back
    else:            # seen before: only lessons that match this change and weren't shown yet
        pick = relevant[:SHOW_AT_ONCE]
    strong, quiet, spread_cache = {}, [], dict(state.get("spread") or {})
    noted = set(state.get("noted") or [])
    if kind == "write" and pick:
        # Pause only for a lesson the change is clearly about (strong_hits). Without one, the lessons the change matches
        # at all go in as context, and the rest wait: a one-line note says the file has lessons, once per session.
        in_lessons = {}
        for ls in files.values():
            for l in ls:
                for k in set(l.get("keys") or []):
                    in_lessons.setdefault(k, set()).add(l.get("id"))
        count = {k: len(v) for k, v in in_lessons.items()}
        own = {os.path.splitext(os.path.basename(r.rstrip("/")))[0] for r in rels}
        # A lesson with no code words at all (older anchors) can't be matched: it pauses as before.
        strong = {l.get("id"): h for l in pick if l not in wide   # the team's repo-wide rules: context, never a pause
                  for h in ((strong_hits(l, text, root, count, own, spread_cache) if l.get("keys") else ["(any)"]),) if h}
        if not strong:
            quiet = [r for r in rels if r not in noted and r not in seen_files]
            pick = [l for l in pick if score(l, text) > 0]
    listed = []
    if kind == "read" and first_look and pick:
        # A read has no change to match, so the few above are just the most severe. The file's other lessons go in one
        # line each: a lesson's code words are often what an agent repeating its mistake would NOT write (#269's "check
        # repo_links"), so waiting for an edit to match them can miss it. Not marked seen: an edit that matches one
        # later still shows it in full.
        listed = [l for l in candidates[:shown_for] if l not in pick and l.get("id") not in seen
                  and l.get("id") not in listed_before][:max(0, LIST_AT_MOST - len(pick))]
    shown_ids = {l.get("id") for l in pick}
    related = [l for l in related if l.get("id") not in seen and l.get("id") not in shown_ids][:SHOW_RELATED]
    if not pick and not related and not new_facts and not quiet:
        return say("", [], "read", [], recalled())
    if pick:
        seen_files.update(rels)
    noted.update(quiet)
    seen.update(l.get("id") for l in pick + related)
    seen_facts.update(new_facts)
    listed_before.update(l.get("id") for l in listed)
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump({"files": sorted(seen_files), "lessons": sorted(i for i in seen if i),
                   "listed": sorted(i for i in listed_before if i), "facts": sorted(seen_facts),
                   "noted": sorted(noted), "spread": spread_cache}, f)
    if related:   # lessons about other files, shown because the code written uses what they're about
        try:
            note_done(session, related=[l.get("id") for l in related if l.get("id")])
        except Exception:
            pass
    if quiet and not pick and not related and not new_facts:   # lessons about the file, none about this change
        n = sum(len(by_file.get(r) or []) for r in quiet)
        how = (f"python3 .codela/lessons_for.py {' '.join(quiet)}" if os.path.exists(os.path.join(root, ".codela",
               "lessons_for.py")) else ".codela/lessons.md")
        return say(f"Codela: {n} production lesson{'s are' if n != 1 else ' is'} about {', '.join(quiet)}; none is "
                   f"about what this change touches. `{how}` lists them if your change goes further.", [], "read", [],
                   recalled())
    if related and not pick:   # new code using what lessons about other files are about: context, never a pause
        text_out = related_text(related, written)
        if new_facts:
            text_out += "\n" + facts_text(new_facts, facts)
        return say(text_out, [l.get("id") for l in related if l.get("id")], "read", new_facts,
                   recalled(l.get("id") for l in related))
    if not pick:   # only production facts: context, never a pause
        return say(facts_text(new_facts, facts), [], "read", new_facts, recalled())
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
        lines += elsewhere_line(l)
    if listed:
        lines.append(f"Also about {'these files' if len(rels) > 1 else 'this file'}, one line each (check your change "
                     "against them too; the lesson's file has the details):")
        lines += [f"- [{l.get('severity', '')}] {short(l.get('summary', ''))} → {l.get('file', '')}"
                  for l in listed]
    more = [l for l in candidates[:shown_for] if l.get("id") not in seen and l.get("id") not in listed_before]
    if more:
        how = (f"python3 .codela/lessons_for.py {' '.join(rels)}" if os.path.exists(os.path.join(root, ".codela",
               "lessons_for.py")) else ".codela/lessons.md")
        about = "these files" if len(rels) > 1 else "this file"
        if listed:
            lines.append(f"({len(more)} more lesson{'s' if len(more) != 1 else ''} about {about}; `{how}` lists them all.)")
        else:
            lines.append(f"({len(more)} more lesson{'s' if len(more) != 1 else ''} about {about} "
                         f"{'don' if len(more) != 1 else 'doesn'}'t match this change; `{how}` lists them all.)")
    text_out = "\n".join(lines)
    if related:   # the team's "*" rules matched too (pick): add the lessons about other files after them
        text_out += "\n" + related_text(related, written)
    if new_facts:
        text_out += "\n" + facts_text(new_facts, facts)
    back, back_ids = recalled(l.get("id") for l in pick + related)
    if back:
        text_out += "\n" + back
    if kind == "write" and strong and first_look:   # the change does what a lesson is about and the file wasn't read
        # first: pause once so the agent checks it
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                      "permissionDecisionReason": text_out + "\nCodela paused this once so you can check "
                                      "your change against these lessons. Then run it again."}}
    else:
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text_out}}
    sys.stdout.write(json.dumps(out))
    sys.stdout.flush()
    try:
        tell_codela([l.get("id") for l in pick + related + listed if l.get("id")],
                    "paused" if kind == "write" and strong and first_look else "read", new_facts)
    finally:
        tell_codela(back_ids, "recall")


def say(text, ids, how, facts, back):
    """Write a context-only answer (never a pause), with the briefing's recall (`back`: text, ids) after it, and tell
    Codela what was shown. Nothing to say: nothing is written."""
    back_text, back_ids = back
    text = "\n".join(t for t in (text, back_text) if t)
    if not text:
        return
    sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}))
    sys.stdout.flush()
    try:
        tell_codela(ids, how, facts)
    finally:
        tell_codela(back_ids, "recall")


def short(text):
    """A lesson's rule for a one-line listing: whole up to SHORT_CHARS, else cut at the next word."""
    text = " ".join(str(text or "").split())
    if len(text) <= SHORT_CHARS:
        return text
    cut = text.find(" ", SHORT_CHARS)
    return text if cut == -1 else text[:cut].rstrip(",;:") + "…"


def elsewhere_line(l):
    """Where Codela found the same mistake still in existing code (anchors "elsewhere", private repos only): the agent
    tells the person and asks, never changes those places unasked."""
    places = [p for p in (l.get("elsewhere") or []) if isinstance(p, str) and p][:6]
    if not places:
        return []
    return ["   Codela also found the same mistake in existing code: " + ", ".join(f"`{p}`" for p in places) +
            ". Don't change those unasked: when you're done, tell the person and ask whether to fix them too."]


def elsewhere(files, text, written):
    """Lessons about other files whose code words (`keys`) the new code uses, best match first, then the most severe.
    Only for production code: tests, docs and the agents' own files get none (NOT_CODE)."""
    if not text or not any(not NOT_CODE.search(r) for r in written):
        return []
    order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    found, at = {}, {}
    for path, ls in files.items():
        if path == "*":
            continue                  # the team's code-word rules: already matched against every change (`wide`)
        for l in ls:
            if not isinstance(l, dict):
                continue
            i = l.get("id")
            at.setdefault(i, []).append(path)
            if i not in found:
                n = score(l, text)
                found[i] = (-n, order.get(l.get("severity"), 4), len(found), l) if n else None
    out = []
    for i, hit in sorted(((i, h) for i, h in found.items() if h), key=lambda x: x[1][:3]):
        words = [str(k).strip("/").split(".")[0] for k in hit[3].get("keys") or [] if str(k).strip("/") in text]
        about = next((p for p in at[i] if any(w and w in p for w in words)), at[i][0])   # the file it names, if any
        out.append(dict(hit[3], about=about))
    return out


def related_text(related, written):
    where = "this file" if len(written) == 1 else "these files"
    if any(l.get("imported") for l in related):
        head = (f"Codela: no lesson is about {where} yet, but your change uses code that your team's rules and "
                "Codela's lessons about other files in this repo are about. Check it against them, and open the file "
                "each one points to for the details:")
    else:
        head = (f"Codela: no lesson is about {where} yet, but your change uses code that these production lessons "
                "about other files in this repo are about. Check it against them, and open a lesson's file for the "
                "evidence and ways to fix it:")
    return "\n".join([head] + [f"- [{l.get('severity', '')}] {l.get('summary', '')} → {l.get('file', '')} (about "
                               f"{l.get('about', '')})" for l in related])


def facts_text(rels, facts):
    """How the files' code behaves in production (measured by Codela over the last week, read daily)."""
    lines = [f"Codela: how {', '.join(rels)} behave{'s' if len(rels) == 1 else ''} in production (measured by Codela "
             f"{facts_when()}):"]
    for rel in rels:
        lines += [f"- {line}" for line in facts.get(rel) or [] if isinstance(line, str)][:5]
    lines.append("Keep busy and slow paths fast: don't add database queries or calls to other services to them, and "
                 "don't add work inside loops there.")
    return "\n".join(lines)


def facts_when():
    return f"over the 7 days to {FACTS_AS_OF}" if FACTS_AS_OF else "over the last week"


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
        if not isinstance(k, str) or not k or k.strip("/") not in text:
            continue                  # not there at all: no pattern to build (new code is matched against every lesson)
        if "/" in k:   # a route or path: whole segments, with or without its leading slash
            core = re.escape(k.strip("/"))
            n += re.search(r"(?:(?<=/)|(?<![A-Za-z0-9_./-]))" + core + r"(?![A-Za-z0-9_/-])", text) is not None
        elif "." in k or "-" in k:
            n += re.search(r"(?<![A-Za-z0-9_.-])" + re.escape(k) + r"(?![A-Za-z0-9_-])", text) is not None
        else:
            n += re.search(r"(?<![A-Za-z0-9_])" + re.escape(k) + r"(?![A-Za-z0-9_])", text) is not None
    return n


def tell_codela(ids, how, facts=None, problems=None):
    key = os.environ.get("CODELA_KEY", "")
    if not (ids or facts or problems) or not (key or REPORT or os.environ.get("CLAUDE_CODE_REMOTE")):
        return
    import urllib.request
    headers = {"Content-Type": "application/json", "User-Agent": "codela-before-edit/1"}
    if key:
        headers["X-Codela-Key"] = key
    if REPORT.startswith("cdc_"):
        headers["X-Codela-Report"] = REPORT
    body = {"lesson_ids": ids, "how": how, **({"facts": list(facts)[:5]} if facts else {}),
            **({"problems": list(problems)[:5]} if problems else {})}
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
