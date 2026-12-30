#!/usr/bin/env python3
"""Codela: show this repo's production lessons to the coding agent when it opens or edits the code they're about.

Claude Code runs this before it reads or edits a file (a PreToolUse hook in .claude/settings.json), and Codex before it
edits a file or runs a shell command (.codex/hooks.json; Codex edits with apply_patch and reads with shell commands). It
looks the file up in .codela/anchors.json, which Codela keeps up to date with the lessons in .codela/lessons/:

- once the agent has written something, Codela reads what it wrote, in the background, and the agent gets the lessons that is
  about with its next step (Look). Nothing waits. A task that is over sooner is held once, before it finishes or pushes, for
  the ones it hasn't seen (late_lessons);
- where Codela can't be reached or can't look: the first time in a session the agent opens or changes a file, by a tool or a
  shell command, that file's lessons are added to what it sees, one line each, as background (LIST_AT_MOST). Never a pause,
  never again at later edits: which lesson an edit is about can't be told from shared words (evals/real-use, Dec 26, 2026);
- how the file's code behaves in production, the first time it's opened;
- the agent pushes, or opens or merges a pull request (`before_push`): Codela's check reads this request's change against
  every lesson (app/finish_check.py, a careful reading, some seconds) and the push is held once when it makes a mistake
  the repo already learned from, naming the place. Run again, it goes through;
- the agent is about to finish (Stop, `finish`): the same check for what wasn't pushed. Out of Codela's reach, the
  questions of the lessons listed about the changed files whose specific code words the change holds, once each.

A file is looked up in the copy of the repo it's in (the nearest .codela/anchors.json above it), so an agent working in
a second copy (a worktree, a parallel checkout) gets that copy's lessons; a shell command's leading `cd <dir> &&` says
where its paths are. A script fed to python, node, bash… through a here-document is code: the files it names count.
When Claude Code has summarised the conversation since, a file's lessons are listed once more (shown_state).

When a person sends a request (UserPromptSubmit, Claude Code and Codex), it adds how the pages the request mentions
behave in production and, once per session, how the repo's latest changes did. At most every few minutes (LIVE_EVERY_S)
it also asks Codela, with the repo's report token and a short timeout (LIVE_TIMEOUT), for the repo's open production
problems, and tells the agent about the ones this copy of the repo doesn't have yet (a session already open, or a copy
not pulled): once per session each, and `python3 .codela/lessons_for.py --fix <id>` prints the task when the person wants
it fixed. No network, no answer in time, anything odd: nothing is said.

In Claude Code the person sees one short line, only when something happened: a new production problem, a change that was
held or questioned, and how the correction came out. Counted from this session's own state, never guessed. Codex gets no
such line (its hook format isn't Claude Code's), nor does Antigravity: there the check asks the agent to say it (TELL).
Gemini CLI runs it too (.gemini/settings.json: BeforeTool, AfterTool, BeforeAgent, AfterAgent). OpenCode does through
Codela's plugin for it (.opencode/plugin/codela.js), which speaks Claude Code's words and says who it is (CODELA_AGENT).
Google Antigravity (its app, terminal and editor) runs it from .agents/hooks.json (PreInvocation, PreToolUse, Stop).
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
CONVERSATION = ""    # Antigravity: the conversation this is (a helper agent has its own inside the person's, SESSION)
TRANSCRIPT = ""      # Claude Code's own record of the session (JSON lines), to see when it was summarised (shown_state)
SUMMARISED = b'"subtype":"compact_boundary"'   # the line it leaves there each time; quoted in other text it's escaped
LOOK_BACK_BYTES = 1 << 26   # never read more of it than this at once
SESSION = ""         # this Claude Code / Codex session, for what the person is told Codela did (tally)
PLUGIN = os.environ.get("CODELA_AGENT", "")   # "OpenCode": Codela's plugin for it runs this (.opencode/plugin/codela.js)
CLAUDE = bool(PLUGIN or os.environ.get("CLAUDE_PROJECT_DIR"))   # the person can be told: Claude Code (it sets this for
#                                                                 hooks), Gemini CLI (it sets it too), OpenCode; not Codex
AGENT = PLUGIN or "Claude"     # who the person's lines name; "Gemini" / "Antigravity" when they run this
# Gemini CLI's names for the same moments and tools (.gemini/settings.json; read from its 0.74 package). It takes added
# context only after a tool ran, so what a read or an edit brings up is worked out before it (BeforeTool, where an edit
# can still be paused), kept, and handed over at the next AfterTool (`emit`, `hand_over`).
GEMINI_EVENTS = {"BeforeTool": "PreToolUse", "BeforeAgent": "UserPromptSubmit", "AfterAgent": "Stop"}
GEMINI_TOOLS = {"read_file": "Read", "write_file": "Write", "replace": "Edit", "run_shell_command": "Bash"}
# Google Antigravity's (.agents/hooks.json; its docs, and its real CLI 1.6.1 run against a stand-in model). It takes added
# context only just before it calls the model (PreInvocation), so that's kept and handed over then, like Gemini CLI's.
# The second name of each file tool is the one its older versions use.
ANTIGRAVITY_TOOLS = {"read_file": "Read", "view_file": "Read", "write_file": "Write", "write_to_file": "Write",
                     "edit_file": "Edit", "replace_file_content": "Edit", "run_command": "Bash"}
ANSWERED = False     # Antigravity logs an error when a hook prints nothing: `{}` is printed then
GEMINI_FILES = "--- Content from referenced files ---"   # after it: the text of files the person named with @, not their words
FACTS_AS_OF = ""     # the day the production facts' week ends ("Dec 9"), read from anchors.json
SHOW_AT_ONCE = 3       # the team's own repo-wide rules ("*") shown for one change
LIST_AT_MOST = 15      # a file's lessons listed the first time it's opened
SHORT_CHARS = 160    # a listed lesson's rule, cut at a word past this
BRIEF_FACTS = 3         # production fact lines in it
STOP_AT_ONCE = 3        # lessons' check questions put to the agent before it finishes
LIVE_API = "https://api.usecodela.com/api/agent/open-problems"
LIVE_EVERY_S = 300      # ask Codela for open production problems at most this often per session
LIVE_TIMEOUT = 1.5      # …and never wait longer than this for it (the person is waiting for their reply)
TASK_ID = re.compile(r"^[0-9a-f]{8}$")
LOOK_API = "https://api.usecodela.com/api/agent/on-topic"
LOOK_GAP_S = 15          # between two looks at what's being written (Look)
LOOKS_A_REQUEST = 12     # …and in one request at most
LOOK_WAIT_S = 90         # a look is given up after this; nothing waits for it meanwhile
LOOK_OFF_S = 1800        # Codela couldn't look: a file's lessons are listed again for this long before it's asked again
LOOK_CHARS = 20000       # of what was written since the last look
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
# Not production code: tests, docs, evals, examples, and the agents' and Codela's own files (the folders of Codela's
# `lesson_prs.is_non_runtime_file`). New code there gets no lessons from elsewhere (it would also use up the
# once-per-session showing before the real code is written), and it is never part of the change the finish check judges.
NOT_CODE = re.compile(r"(?:^|/)(?:\.codela|\.claude|\.codex|\.gemini|\.opencode|\.agents|\.cursor|\.github|docs?|tests?|__tests__|spec|evals?|examples?)/"
                      r"|(?:^|/)test_[^/]*$|_test\.[a-z]+$|\.(?:test|spec)\.[a-z]+$|\.(?:md|mdx|rst)$", re.I)
# A shell command that may change a file it names: redirection, in-place editors, copies and moves, scripts.
WRITES = re.compile(r">|\btee\b|\bsed\b[^|;&]*\s-i|\bperl\b[^|;&]*\s-p?i|\b(cp|mv|dd|truncate|patch|ed|ex)\b|"
                    r"\b(python3?|node|ruby)\b|\bgit\s+(apply|checkout|restore)\b|\bapply_patch\b")
# Message text in a command (git commit -m "…", gh pr create --body "…", a here-document's body): words there name
# files without touching them, so they're left out before looking for files and writes.
MESSAGE_ARG = re.compile(r"""(?:^|\s)(?:-[a-zA-Z]*m|--message|--body|--title|--notes|-F)(?:\s+|=)("(?:[^"\\]|\\.)*"|'[^']*')""")
NOT_A_FILE = re.compile(r"\d*>>?\s*/dev/null\b|\d*>&\s*\d+|&>\s*/dev/null\b")
HEREDOC = re.compile(r"""<<-?\s*(['"]?)([A-Za-z_][A-Za-z0-9_]*)\1""")
# A here-document fed to one of these is a script (code that may write files), not message text.
QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")   # quoted text in a shell command
INTERPRETER = re.compile(r"(?:^|[\s/])(?:python[0-9.]*|node|deno|bun|ruby|perl|bash|sh|zsh)(?:\s|$)")
SEPARATOR = re.compile(r"&&|\|\||;|\||\(|\n")   # between commands: the here-document belongs to the last one
# A shell command writes a file it names only when the file is where its output goes or what a writing tool changes:
# a command that only mentions it (a prompt, a grep, a cat) reads it.
REDIRECT = re.compile(r"(?<![0-9&])>>?\s*(['\"]?)([^\s'\";&|)]+)\1")
WRITE_TOOL = re.compile(r"\btee\b|\bsed\b[^|;&]*\s-i|\bperl\b[^|;&]*\s-p?i|\b(cp|mv|dd|truncate|patch|ed|ex|install|rsync)\b|"
                        r"\bgit\s+(apply|checkout|restore)\b|\bapply_patch\b")
LEADING_CD = re.compile(r"""^\s*cd[ \t]+("[^"]+"|'[^']+'|[^\s;&|]+)[ \t]*(?:&&|;|\n)""")
# A name given a plain value as a command's first step (`W=/tmp/copy;`), and its use ($W, ${W}). Nothing worked out by the shell: $(…), `…`.
ASSIGNS = re.compile(r"""^\s*(?:export[ \t]+)?([A-Za-z_]\w*)=("(?:[^"\\`$]|\$(?!\())*"|'[^']*'|(?:[^\s;&|"'\\`$()]|\$(?!\())*)[ \t]*(?:&&|;|\n)""")
VARIABLE = re.compile(r"\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)\})")
# The files a Codex patch touches: "*** Update File: path", "*** Add File: …", "*** Delete File: …", "*** Move to: …".
PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+?)\s*$|^\*\*\* Move to: (.+?)\s*$", re.M)
# Source code, for the briefing's recall at the first code write (`code_written`): not config, data or text.
_EXT = r"py|pyi|ipynb|ts|tsx|js|jsx|mjs|cjs|vue|svelte|go|rb|java|kt|kts|scala|rs|php|cs|swift|c|h|cc|cpp|hpp|m|mm|ex|exs|" \
       r"erl|clj|dart|lua|sql"
CODE_EXT = re.compile(rf"\.(?:{_EXT})$", re.I)
CODE_PATH = re.compile(rf"(?<![\w./~-])((?:\.{{0,2}}/)?[\w./-]*\w\.(?:{_EXT}))(?![\w.-])", re.I)


def repo_root(data):
    """Claude Code says where the project is; Codex gives the working directory, which may be a folder inside it."""
    if os.environ.get("CLAUDE_PROJECT_DIR") and AGENT not in ("Gemini", "Antigravity"):   # Gemini's is only where it was started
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


def spelled_out(command):
    """The command with the names it gives a value at its start written out: `W=/tmp/copy; cd $W/app && …` starts with `cd /tmp/copy/app`. Only
    plain values, and only in those first steps. An agent that keeps its copies' folder in a name wrote and pushed there unseen: a quarter
    of the writing commands of one of Codela's own sessions (Dec 28, 2026)."""
    known, rest = {}, command

    def fill(text):
        return VARIABLE.sub(lambda m: known.get(m.group(1) or m.group(2), m.group(0)), text)

    while True:
        m = ASSIGNS.match(rest)
        if not m:
            break
        value, rest = m.group(2), rest[m.end():]
        known[m.group(1)] = value[1:-1] if value[:1] == "'" else fill(value.strip('"'))
    return fill(rest) if known else command


def leading_cd(command, cwd):
    """Where a command's relative paths point when it starts with `cd <dir> &&` (agents do this all the time)."""
    m = LEADING_CD.match(command or "")
    if not m:
        return cwd
    target = os.path.expanduser(m.group(1).strip("'\""))
    if "$" in target or "`" in target:
        return cwd                       # a folder only the shell knows: as if the command didn't say one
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
        bare = QUOTED.sub(" ", seg)   # a tool named inside quotes is text (a jq filter's `.patch`), not a command
        if WRITE_TOOL.search(bare) or INTERPRETER.search(bare):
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


def stem(w):
    for suf in ("ing", "ed", "es", "s"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            if suf == "es" and not re.search(r"(?:s|x|z|ch|sh)es$", w):
                continue      # "charges" is "charge" + s ("charg" never matched "charge"); "boxes" is "box" + es
            return w[: -len(suf)]
    return w


def word_list(text):
    """The meaningful words of a request, a topic or a page path, in order: lowercase, split at punctuation and
    camelCase, roughly singular ("checks" = "check"), without common words."""
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text or ""))
    return [stem(w) for w in re.split(r"[^A-Za-z0-9]+", text.lower()) if len(w) >= 3 and not w.isdigit()
            and w not in STOP]


def words_of(text):
    return set(word_list(text))


GENERIC_STEMS = {stem(w) for w in GENERIC}


# A request about how something behaves, not only about something.
BEHAVES = re.compile(r"\b(?:slow\w*|speed\w*|fast\w*|laten\w+|perf\w*|time(?:s|d)?[ -]?outs?|hang\w*|fail\w*|errors?|crash\w*|broken?|breaks|quer(?:y|ies))\b", re.I)


def names_page(prompt, page):
    """Is the request about this page? It gives its address ("/api/agent-events", "/recipes/12" for GET /recipes/{id}), or its whole
    name in a sentence that says how it behaves ("the dashboard feels slow"). One word alone never counts: "keep the lessons fresh"
    brought GET /lessons' numbers and "should Claude check monitoring" POST /api/agent/finish-check's: 16 of the owner's 84 messages of
    two days (Dec 27, 2026), nearly all about prices or the website. Opening the page's file brings them anyway."""
    path = str(page or "").split()[-1].rstrip("/") if page else ""
    parts = [p for p in path.split("/") if p]
    fixed = [p for p in parts if p[0] not in "<{:*" and not p.isdigit()]
    if not path.startswith("/") or not fixed:
        return False
    wanted = "".join("/" + (r"[^/\s?#]+" if p[0] in "<{:*" else re.escape(p)) for p in parts)
    if re.search(r"(?<![\w/-])(?:https?://[^\s/]+)?" + wanted + r"(?![\w-]|/\w)", prompt):
        return True
    name = words_of(fixed[-1])
    return bool(name - GENERIC_STEMS) and any(name <= words_of(x) and BEHAVES.search(x) for x in re.split(r"[.!?\n]+", prompt))


NOTICE = re.compile(r"^\s*<(?:task-notification|system-reminder|local-command-[a-z]+|command-(?:name|message|args)|"
                    r"bash-(?:notification|stdout|stderr|input)|user-prompt-submit-hook)\b")
# A record of what was said aloud on a voice call beside the session (the Claude app's voice mode): the assistant's own
# spoken replies, not a request. Briefed as one, its words picked the lessons: 6 of the owner's 15 briefings on Dec 18,
# 2026 matched what the voice assistant had said ("pull request checks", "fix check"), not what the person asked.
# The record opens "[Latest talk, last line …" or, when the call was a while ago, "[Earlier talk, last line …": the second
# form wasn't known, and 7 of the owner's 31 records (Dec 18-19, 2026) began with it and were briefed as requests.
SPOKEN = re.compile(r"^\s*(?:<voice-call-talk\b|\[[A-Z][a-z]+ talk, last line\b|"
                    r"What follows was passed in\b[^\n]{0,120}voice call)")


def brief(data, root, anchors, live=None, told=None):
    """The task-start briefing (UserPromptSubmit): what this repo learned in production about what's being asked, after
    any open production problems this copy of the repo doesn't have yet (`live`, from live_problems)."""
    prompt = str(data.get("prompt") or "")
    files = anchors.get("files") or {}
    facts = anchors.get("facts") if isinstance(anchors.get("facts"), dict) else {}
    session = str(data.get("session_id") or "")
    state_path = os.path.join(tempfile.gettempdir(),
                              "codela-brief-" + hashlib.sha1(f"{session}:{root}".encode()).hexdigest())
    state = shown_state(state_path)
    seen_facts = set(state.get("facts") or [])
    named = named_files(prompt, files, root)
    lines_facts, fact_files = [], []
    for rel, lines in sorted(facts.items()):
        for line in lines if isinstance(lines, list) else []:
            m = re.search(r"`([^`]+)`", line if isinstance(line, str) else "")
            key = f"{rel}:{m.group(1) if m else ''}"
            hit = rel in named or names_page(prompt, m.group(1) if m else "")
            if hit and key not in seen_facts and len(lines_facts) < BRIEF_FACTS:
                lines_facts.append(f"- {line} ({rel})")
                seen_facts.add(key)
                fact_files.append(rel)
    recent = anchors.get("recent") if isinstance(anchors.get("recent"), dict) and not state.get("recent") else None
    recent_line = recent_text(recent) if recent else ""
    if not lines_facts and not recent_line and not live:
        return
    out = ["Codela, this repo's production memory, before you start:"] + list(live or [])
    if lines_facts:
        out.append(f"How that code behaves in production (measured by Codela {facts_when()}):")
        out += lines_facts
    if recent_line:
        out.append(recent_line)
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump({"facts": sorted(seen_facts), "recent": bool(state.get("recent") or recent_line),
                   "upto": state.get("upto")}, f)
    reply = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "\n".join(out)}}
    if CLAUDE and live:   # the person hears about a new production problem, never that numbers were passed along
        reply["systemMessage"] = f"Codela told {AGENT} about {_n(len(told or []) or 1, 'open production problem')}."
    emit(reply)
    tell_codela([], "brief", sorted(set(fact_files)), told)


def told_path(session):
    return os.path.join(tempfile.gettempdir(), "codela-told-" + hashlib.sha1(session.encode()).hexdigest())


def tally(ids=(), how=""):
    """The lessons put to the agent on the person's current request (tell_codela's "check"). Never raises."""
    if not SESSION or how != "check":
        return
    try:
        path = told_path(SESSION)
        st = read_state(path)
        st["checked"] = sorted(set(st.get("checked") or []) | {x for x in ids if isinstance(x, str) and x})
        with open(path, "w", encoding="utf-8") as f:
            json.dump(st, f)
    except Exception:
        pass


def _n(k, word, plural=None):
    return f"{k} {word if k == 1 else (plural or word + 's')}"


def summary_line(session):
    """The line the person sees when Claude finishes a request: only when Codela's check stopped it on a mistake. Listing
    lessons as background isn't worth a line: until Dec 26, 2026 it said "N production lessons shown", and of the ones
    shown at edits 1 in 10 was about the change (evals/real-use). Clears the request's tally."""
    path = told_path(session)
    checked = read_state(path).get("checked") or []
    try:
        os.remove(path)
    except OSError:
        pass
    return (f"Codela on this request: asked {AGENT} to check its change against {_n(len(checked), 'lesson')} it may have "
            "missed.") if checked else ""


def done_path(session):
    return os.path.join(tempfile.gettempdir(), "codela-done-" + hashlib.sha1(session.encode()).hexdigest())


def read_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except Exception:
        return {}


def shown_state(path):
    """What this session was already shown (the edit reminder's or the briefing's state). When Claude Code has since
    summarised the conversation to make room, the agent no longer has it in front of it, so it starts again: the next
    time a file is opened its lessons are listed once more. `before`: what was shown before that, for the check before
    it finishes. `upto`: how much of the transcript was looked at. `summed`: how often that happened (Look.after_summary)."""
    state = read_state(path)
    if not TRANSCRIPT:
        return state
    try:
        size = os.path.getsize(TRANSCRIPT)
        start = state.get("upto") if isinstance(state.get("upto"), int) and state["upto"] <= size else 0
        start = max(start, size - LOOK_BACK_BYTES)
        known, state["upto"] = len(state) > 0, size
        if not known or start >= size:
            return state
        found, tail = False, b""
        with open(TRANSCRIPT, "rb") as f:
            f.seek(max(0, start - len(SUMMARISED) + 1))
            while not found:
                block = f.read(1 << 23)
                if not block:
                    break
                found = SUMMARISED in tail + block
                tail = block[-len(SUMMARISED):]
        if found:
            state["before"] = sorted(set(state.get("before") or []) | set(state.get("listed") or [])
                                     | set(state.get("lessons") or []))
            state["files"], state["lessons"], state["listed"], state["facts"] = [], [], [], []
            state["summed"] = int(state.get("summed") or 0) + 1
        if found or size - start > 1 << 22:   # kept, so the same stretch isn't read again at every edit
            with open(path, "w", encoding="utf-8") as f:
                json.dump(state, f)
    except OSError:
        pass
    return state


def new_request(session, roots):
    """A person's new request: what Claude changes, the lessons shown for new code, and what was briefed count afresh,
    so the check before it finishes asks only about this request's changes. Kept for the session: what was already
    asked, shown or listed (never twice). Before this, a file edited three requests earlier, or a lesson briefed then,
    brought questions to a turn that changed nothing (the owner's session, Dec 16, 2026). Codela's engine check asks
    again on a later request (`asked_now`): it judges that request's own change, so a lesson it flags then is a new
    repeat, and a long session used to ask each lesson once in hours (the owner's test, Dec 16, 2026)."""
    path = done_path(session)
    state = read_state(path)
    bases = {}
    for root in roots:   # the commit each copy is at now: committed work counts too (base_of), and its branch
        sha = head_of(root)
        if sha:
            bases[root] = sha
            bases[BRANCH_KEY + root] = branch_of(root)
    now = time.time()
    bases[SINCE_KEY] = now
    state.update(since=now, written={}, asked_now=[], checked=[], fixes=[], bases=bases)
    state.pop("verify", None)
    state.pop("no_answer", None)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f)


def note_done(session, root=None, written=()):
    """What this request did, for the check before it's pushed or finishes: when it started (`since`, new_request) and
    the production code files it wrote in each copy of the repo (`written`). Written only when something is new."""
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
    if changed:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f)


def head_of(root):
    """The commit this copy of the repo is at, or "" (no git, no commit yet)."""
    try:
        r = subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=root, capture_output=True, text=True,
                           timeout=3)
    except Exception:
        return ""
    sha = r.stdout.strip() if r.returncode == 0 else ""
    return sha if re.fullmatch(r"[0-9a-f]{40,64}", sha) else ""


SINCE_KEY = "since"      # bases[SINCE_KEY]: when the person asked, for a copy that wasn't there yet (stood_at)
BRANCH_KEY = "branch:"   # bases[BRANCH_KEY + root]: the branch the copy was on when the person asked ("" = detached)


def _git_out(root, *args):
    try:
        r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=3)
    except Exception:
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def branch_of(root):
    """The branch this copy is on, or "" (detached, no git)."""
    return _git_out(root, "symbolic-ref", "-q", "--short", "HEAD")


def on_main(root):
    """Is this copy on the repo's main branch itself? What's pushed from there never gets a pull request."""
    here = branch_of(root)
    ref = _git_out(root, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD")
    return bool(here) and (here == ref.split("/", 1)[-1] if ref else here in ("main", "master"))


def main_base(root):
    """Where this branch left the repo's main branch (the remote's default, else origin/main or origin/master), or ""."""
    ref = _git_out(root, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD")
    for cand in ([ref] if ref else []) + ["origin/main", "origin/master"]:
        if _git_out(root, "rev-parse", "-q", "--verify", cand + "^{commit}"):
            sha = _git_out(root, "merge-base", "HEAD", cand)
            if re.fullmatch(r"[0-9a-f]{40,64}", sha):
                return sha
    return ""


def stood_at(root, since):
    """The commit a copy of the repo was at at `since`, or when it was made if that's later: git keeps a list of where each copy's
    HEAD has been (its reflog, one per worktree). "" when it can't say."""
    if not isinstance(since, (int, float)):
        return ""
    when = time.strftime("%Y-%m-%d %H:%M:%S +0000", time.gmtime(since - 1))      # git keeps whole seconds
    sha = _git_out(root, "rev-parse", "-q", "--verify", "HEAD@{" + when + "}")
    return sha if re.fullmatch(r"[0-9a-f]{40,64}", sha) else ""


def base_of(root, bases):
    """What this request's change is measured against: the commit the copy was at when the person asked (new_request),
    so work Claude committed during the request still counts, else the last commit. Cloud sessions are told to commit
    and push before they finish; against HEAD the engine check then saw nothing and the older rule asked instead (the
    owner's session, Dec 16, 2026)."""
    bases = bases if isinstance(bases, dict) else {}
    sha = bases.get(root)
    if not (isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40,64}", sha)):
        # A copy new_request didn't know: made during the request, or never worked in before. Measured against HEAD, work
        # committed there was no change at all: from Dec 19 to 26, 2026 the check before finishing said nothing about
        # nearly every change of Codela's own agent, which makes a new worktree per change and commits before it ends.
        sha = stood_at(root, bases.get(SINCE_KEY))
        if not sha:
            return "HEAD"
        bases = {**bases, BRANCH_KEY + root: branch_of(root)}
    try:
        r = subprocess.run(["git", "cat-file", "-e", sha + "^{commit}"], cwd=root, capture_output=True, timeout=3)
        exists = r.returncode == 0
    except Exception:
        exists = False
    # Switched branches since the person asked (or the start commit is no longer behind this one: reset, rebase)?
    # Then the change is this branch's own work since it left main: diffed against the old commit, it took in other
    # people's merged work the new branch already had, and asked about lessons on files Claude never touched (the
    # owner's session, Dec 17, 2026: a website-only change was asked about deploy windows and lesson approvals).
    was = bases.get(BRANCH_KEY + root)
    moved = isinstance(was, str) and was != branch_of(root)
    if exists and not moved:
        try:
            r = subprocess.run(["git", "merge-base", "--is-ancestor", sha, "HEAD"], cwd=root, capture_output=True,
                               timeout=3)
            moved = r.returncode == 1
        except Exception:
            pass
    if moved:
        mb = main_base(root)
        if mb:
            return mb
    return sha if exists else "HEAD"


def git_changed(root, since, bases=None):
    """Code files changed in this copy of the repo since the session started, by git: changed against the commit the
    request started from (`base_of`; committed since or not, staged or not) and new untracked files, modified after
    `since` (a change the person left before the session isn't the agent's). A fallback for writes the hook didn't
    see; no git: none."""
    if not isinstance(since, (int, float)):
        return []
    out = []
    for args in (["diff", "--name-only", "--relative", base_of(root, bases)],
                 ["ls-files", "--others", "--exclude-standard"]):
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


def confirm_writes(root, rels, bases=None):
    """The files the hook saw being written that git agrees changed (against the request's start, `base_of`, or new
    and untracked). A shell command is only read for writes, so a read can look like one: reading a pull request with
    `--jq '…select(.filename=="shop/routes.py")|.patch'` counted as writing shop/routes.py (a file not even in that
    copy), and the finish check then asked about lessons on a request that changed no code (the owner's session,
    Dec 17, 2026). No git (or it fails): the hook's own list, as before."""
    rels = [r for r in rels or [] if isinstance(r, str)]
    if not rels:
        return []
    seen = set()
    for args in (["diff", "--name-only", "--relative", base_of(root, bases)],
                 ["ls-files", "--others", "--exclude-standard"]):
        try:
            r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=3)
        except Exception:
            return rels
        if r.returncode != 0:
            return rels
        seen |= {x.strip() for x in r.stdout.splitlines() if x.strip()}
    return [r for r in rels if r in seen]


def said(session, data=None, first=""):
    """Claude is finishing for good (no check left to ask): tell the person, in Claude Code, what Codela did on this
    request (`first`: how the re-check of its correction came out; then the request's summary and what a fix cost).
    Nothing to say: nothing is written."""
    line = summary_line(session) if CLAUDE and session else ""
    fix = ""
    try:
        fix = fix_usage(session, data or {})
    except Exception:
        pass
    line = "\n".join(x for x in (first, line, fix) if x) if CLAUDE else ""
    if line:
        emit({"systemMessage": line})


# A Codela fix task named in the person's request: its file, its `Codela-fix:` line, or the short "Codela task <id>"
# prompt the dashboard's links carry.
FIX_REF = re.compile(r"(?:\.codela/fixes/|Codela-fix:\s*`?|Codela task |--fix\s+)([0-9a-f]{8})\b")
# The line a fix carries, when the agent writes it: into a file, a commit or a pull request. Only opening a task isn't
# working on it: on Dec 27, 2026 the owner was told a fix nobody was making had used 26.1M tokens, a session's whole work.
FIX_LINE = re.compile(r"Codela-fix:\s*`?([0-9a-f]{8})\b")
WRITES_WORDS = re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?commit\b|\bgh\s|<<")
# API list prices per million tokens (input, output, cache read, 5-minute cache write), as app/usage.py's PRICES;
# a 1-hour cache write is 2x input. Only for the person's line; Codela prices what's reported itself.
PRICES = {"opus": (4.0, 20.0, 0.20, 5.0), "sonnet": (2.0, 10.0, 0.10, 2.5), "haiku": (0.10, 0.50, 0.01, 0.125)}


def fix_written(args, command):
    """The fix tasks whose line the agent is writing now."""
    text = " ".join(str(args.get(k) or "") for k in ("content", "new_string"))
    return FIX_LINE.findall(text + (command if WRITES_WORDS.search(command) else ""))


def note_fix(session, ids):
    """Remember, for this request, the fix tasks it works on (`fixes`, reset by new_request)."""
    if not ids or not session:
        return
    path = done_path(session)
    state = read_state(path)
    have = list(state.get("fixes") or [])
    new = [i for i in dict.fromkeys(ids) if i not in have]
    if new:
        state["fixes"] = (have + new)[:3]
        if not isinstance(state.get("since"), (int, float)):
            state["since"] = time.time()
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f)


def _when(ts):
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _lines_back(path, block=1 << 20):
    """A JSONL file's lines, newest first, read in blocks from the end (a long session's transcript is large)."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        pos, rest = f.tell(), b""
        while pos > 0:
            step = min(block, pos)
            pos -= step
            f.seek(pos)
            chunk = f.read(step) + rest
            parts = chunk.split(b"\n")
            rest = parts[0]
            for part in reversed(parts[1:]):
                if part.strip():
                    yield part
        if rest.strip():
            yield rest


def tokens_since(transcript, since):
    """The tokens this request used, from Claude Code's own transcript (and its helper agents' ones): each model
    message once (Claude Code writes a message's usage on every content block's line), from `since` on.
    {input, output, cache_read, cache_write, cache_write_1h, model, cost_usd}, or None without a transcript."""
    if not transcript or not os.path.isfile(transcript) or not isinstance(since, (int, float)):
        return None
    seen, tot, models = set(), {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "cache_write_1h": 0}, {}
    cost = 0.0

    def take(line):
        nonlocal cost
        try:
            d = json.loads(line)
        except ValueError:
            return True
        if d.get("type") != "assistant":
            return True
        t = _when(d.get("timestamp"))
        if t is not None and t < since - 1:
            return False
        m = d.get("message") or {}
        u, mid = m.get("usage") or {}, m.get("id") or d.get("uuid")
        if not u or mid in seen:
            return True
        seen.add(mid)
        g = lambda k: int(u.get(k) or 0)  # noqa: E731
        one_h = min(int((u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0),
                    g("cache_creation_input_tokens"))
        tot["input"] += g("input_tokens")
        tot["output"] += g("output_tokens")
        tot["cache_read"] += g("cache_read_input_tokens")
        tot["cache_write"] += g("cache_creation_input_tokens")
        tot["cache_write_1h"] += one_h
        model = str(m.get("model") or "")
        models[model] = models.get(model, 0) + g("output_tokens") + 1
        fam = next((k for k in PRICES if k in model), "opus")
        p_in, p_out, p_cr, p_cw = PRICES[fam]
        cost += (g("input_tokens") * p_in + g("output_tokens") * p_out + g("cache_read_input_tokens") * p_cr
                 + (g("cache_creation_input_tokens") - one_h) * p_cw + one_h * p_in * 2) / 1e6
        return True
    for line in _lines_back(transcript):
        if not take(line):
            break
    sub = os.path.join(transcript[:-6] if transcript.endswith(".jsonl") else transcript, "subagents")
    if os.path.isdir(sub):   # helper agents the session started: their own transcripts
        for name in os.listdir(sub):
            p = os.path.join(sub, name)
            if name.endswith(".jsonl") and os.path.getmtime(p) >= since - 1:
                for line in _lines_back(p):
                    if not take(line):
                        break
    if not seen:
        return None
    return {**tot, "model": max(models, key=models.get) if models else "", "cost_usd": round(cost, 4)}


def _k(n):
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{round(n / 1e3)}k" if n >= 1e3 else str(n)


def fix_usage(session, data):
    """When this request worked on a Codela fix task and changed production code: the tokens it used (tokens_since),
    reported to Codela with the task id (numbers only, never the conversation), and one line for the person."""
    if AGENT != "Claude":
        return ""                       # no transcript in Claude Code's format: never guess what a fix used
    state = read_state(done_path(session))
    fixes = [i for i in state.get("fixes") or [] if re.fullmatch(r"[0-9a-f]{8}", str(i))]
    if not fixes:
        return ""
    root = repo_root(data)
    written = any(state.get("written", {}).values()) if isinstance(state.get("written"), dict) else False
    if not written and not git_changed(root, state.get("since"), state.get("bases")):
        return ""                       # it read the task but changed no code: not a fix (yet)
    use = tokens_since(str(data.get("transcript_path") or ""), state.get("since"))
    if not use:
        return ""
    state["fixes"] = []                 # said once per request
    with open(done_path(session), "w", encoding="utf-8") as f:
        json.dump(state, f)
    total = use["input"] + use["output"] + use["cache_read"] + use["cache_write"]
    global REPORT
    if not REPORT:
        anchors = read_state(os.path.join(root, ".codela", "anchors.json"))
        REPORT = anchors.get("report") if isinstance(anchors.get("report"), str) else ""
    kept = False
    try:
        kept = post_codela({"fix_usage": {"task": fixes[0], "since": round(float(state.get("since") or 0)),
                                          **{k: use[k] for k in ("input", "output", "cache_read", "cache_write",
                                                                 "cache_write_1h", "model")}}})
    except Exception:
        pass
    return (f"Codela: this fix (task {fixes[0]}) used {_k(total)} tokens, about ${use['cost_usd']:.2f} at API prices."
            + (" Codela keeps the total on its dashboard." if kept else ""))


def finish(data):
    """Stop: before the agent finishes, Codela's check of this request's change (`engine_pick`), when it wasn't already checked before a push,
    or its answer when that push didn't wait for it. The stop is blocked once with what it found; a Stop that comes from that
    (stop_hook_active) finishes. When Codela can't answer (no network, not turned on), nothing is asked: lessons picked here by shared words were
    right about one time in six (evals/public-repo, evals/real-use), and until Dec 26, 2026 they were asked instead."""
    session = str(data.get("session_id") or "")
    if data.get("stop_hook_active"):
        return said(session, data, recheck(session, data))
    path = done_path(session)
    # asked before a push: how that correction came out, then what's new since
    first = recheck(session, data) if read_state(path).get("verify") else ""
    state = read_state(path)
    written = state.get("written") if isinstance(state.get("written"), dict) else {}
    roots = list(dict.fromkeys([repo_root(data)] + [r for r in written if isinstance(r, str)]))
    late = late_lessons(session, repo_root(data), roots)      # read beside the check below, which this waits for anyway
    engine = engine_pick(roots, state)
    pick, report, digest, root = engine or ([], "", "", "")
    if not pick:
        return ask_late(session, *late()) or said(session, data, first)
    note_check(state, pick, digest, root)
    return ask_checks(path, state, set(state.get("asked") or []), pick, report, ENGINE_HEAD, "\n".join(x for x in (first, timeline(pick)) if x))


# Work leaves the agent's machine here: a push, or a pull request opened or merged with GitHub's tool. `git stash push`
# isn't one.
PUSH = re.compile(r"\bgit\s+(?:-[Cc]\s+\S+\s+|--?[\w-]+(?:=\S+)?\s+)*push\b|\bgh\s+pr\s+(?:create|merge)\b")
GIT_C = re.compile(r"\bgit\s+-C\s+(\"[^\"]+\"|'[^']+'|\S+)\s")
PUSH_CHECKS = 8       # changes checked before a push, per request: one that ships ten branches isn't held up ten times


def pushes(command):
    """Does this shell command push? Quoted text and here-documents that only mention it don't count."""
    return bool(PUSH.search(QUOTED.sub("''", without_messages(command))))


def finish_entry(project):
    """Is Codela's check at the end of a task still in this agent's settings? A team that took that entry out said no to
    its change being sent (the privacy page says so), before a push as much as at the end."""
    if PLUGIN:
        return True                   # OpenCode's plugin has no entries: deleting its file stops everything
    path, event = {"Gemini": (".gemini/settings.json", "AfterAgent"), "Antigravity": (".agents/hooks.json", "Stop")}.get(
        AGENT, (".claude/settings.json" if CLAUDE else ".codex/hooks.json", "Stop"))
    settings = read_state(os.path.join(project, *path.split("/")))
    entries = settings.get("codela") if AGENT == "Antigravity" else settings.get("hooks")
    return "before_edit.py" in json.dumps(entries.get(event) if isinstance(entries, dict) else None)


def before_push(data, command, cwd):
    """The agent is about to push: Codela's check of the change, now, while the agent can still fix it. True when the push
    was held (once per change and mistake; run again, it goes through). Until Dec 26, 2026 the check only ran when the
    agent finished, and an agent told to commit, push and merge on its own had shipped by then: of the 13 repeated
    mistakes in 89 merged changes of Codela's own agent, it caught none (evals/real-use)."""
    session = str(data.get("session_id") or "")
    path = done_path(session)
    state = read_state(path)
    done = [h for h in state.get("checked") or [] if isinstance(h, str)]
    if len(done) >= PUSH_CHECKS or state.get("no_answer") or not finish_entry(repo_root(data)):
        return False
    written = state.get("written") if isinstance(state.get("written"), dict) else {}
    m = GIT_C.search(command)
    here = os.path.join(cwd, m.group(1).strip("'\"")) if m else leading_cd(command, cwd)
    roots = [r for r in [checkout_of(here)] if r]
    if not m and here == cwd:      # it doesn't say which copy: also the ones this request wrote in
        roots += [r for r in written if isinstance(r, str) and os.path.isdir(r) and r not in roots]
    late = late_lessons(session, repo_root(data), roots)
    engine = engine_pick(roots, state, push=bool(re.search(r"\bgit\b[^|;&]*\bpush\b", command)))
    if engine is None:
        return ask_late(session, *late(), push=True)
    pick, report, digest, root = engine
    if pick is None:               # no answer in time: not asked again before every push of this request, only when it finishes (`late`)
        state["no_answer"] = True
    elif digest:
        note_check(state, pick, digest, root)
    if not pick:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f)
        return ask_late(session, *late(), push=True)
    ask_checks(path, state, set(state.get("asked") or []), pick, report, PUSH_HEAD, timeline(pick), push=True)
    return True


def ask_late(session, about, report, push=False):
    """Hold the finish (or the push) once for lessons the change is about that didn't reach the agent while it worked. True when it was held. Not
    a warning: nobody says the change is wrong, only that this is what it's about."""
    global REPORT
    if not about:
        return False
    one = len(about) == 1
    reason = "\n".join([LATE_HEAD.format(what="something" if one else "these things", it="it" if one else "them", then=(
        "Then run the same command again." if push else "Then finish."), todo="do or say about it" if CLAUDE else "change")] + about_lines(about)
        + ([] if CLAUDE else [TELL.format(n=_n(len(about), "production lesson"))]))
    emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}} if push
         else {"decision": "block", "reason": reason})
    REPORT = report
    tell_codela([l["id"] for l in about], "about")
    return True


def note_check(state, pick, digest, root):
    """Remember a change as checked (never twice), and what was asked about it, for the re-check (`recheck`)."""
    state["checked"] = list(state.get("checked") or []) + [digest]
    if pick:
        state["verify"] = {"ids": [l["id"] for l in pick], "hash": digest, "root": root,
                           "stories": {l["id"]: l["story"] for l in pick if l.get("story")}}


# Comment lines don't make a change "about" a lesson: on shop-demo (Dec 17, 2026) a commit that only added a comment to
# shop/routes.py was asked about inventory batching (the same rule as `lessons_for.py --diff`'s `code_lines`).
_DIRECTIVE = re.compile(r"#(?:include|define|undef|ifn?def|if|elif|else|endif|pragma|import|error|warning|line)\b|#!?\[")


def code_lines(lines):
    """The lines that are code: blank lines and whole-line comments (#, //, /* … */ and its * lines, SQL's --, <!-- -->)
    left out. A comment after code keeps the line; C's #include / #define and Rust's #[…] are code."""
    out, block = [], False
    for ln in lines:
        s = ln.strip()
        if block:
            if "*/" in s:
                block = False
                rest = s.split("*/", 1)[1].strip()
                if rest and not rest.startswith(("//", "/*")):
                    out.append(ln)
            continue
        if not s:
            continue
        if s.startswith(("/*", "{/*")):
            rest = s.split("/*", 1)[1]
            if "*/" not in rest:
                block = True
            elif rest.split("*/", 1)[1].strip().strip("}").strip():
                out.append(ln)          # /* note */ call(): code after the comment
            continue
        if (s.startswith(("//", "<!--", "*/", "-- ")) or s in ("--", "*") or s.startswith("* ")
                or (s.startswith("#") and not _DIRECTIVE.match(s))):
            continue
        out.append(ln)
    return out


ENGINE_HEAD = ("Codela: before you finish, check your change against these lessons from this repo's production history: "
            "Codela's check of your change says it may repeat them. Answer each from your diff; if any answer is no, fix "
            "it first (one that isn't about your change: say so in a line and finish):")
LATE_HEAD = ("Codela read your change. This repo learned {what} in production about what you changed, and you haven't seen {it} yet. Check your "
             "change against {it} (the file has the evidence and ways to fix it) and correct it if it doesn't follow. If it already does, there is "
             "nothing to {todo}. {then}")
PUSH_HEAD = ("Codela held this push once: its check of your change says it makes a mistake this repo already learned from. Look "
             "at the place each one names; fix it if it's right (or say in a line why it isn't), then run the command again:")
# Codex and Antigravity show the person nothing of Codela's own, so there the agent is asked to say it. Only when it was held to check its change
# (`ask_checks`, `ask_late`), so the line stands for a check that was really asked for.
TELL = ('If any of them was about your change, end your reply with one short line for the person, starting with "Codela:": '
        "that you checked this change against {n} from this repo, and what you found or fixed. Say only what you did. If "
        "none was about it, leave that line out.")
FINISH_API = "https://api.usecodela.com/api/agent/finish-check"
FINISH_TIMEOUT = 10        # Codela answers in about a second; the person is waiting for Claude to finish
FINISH_WAIT = 40           # ...unless a careful reading is needed: then the hook asks again until it's ready
FINISH_POLL = 1.5          # seconds between asks
DEADLINE = time.time() + 45   # one run of this script never waits past it (Claude Code and OpenCode stop it soon after)
FINISH_MAX_CHARS = 300000  # the change sent; Codela keeps the production files that fit its 60,000-character view
FINISH_MAX_FILES = 50
COPY_MAX_FILES = 200


def ask_checks(path, state, asked, pick, report, head, notice="", push=False):
    """Block the stop (or hold the push) once with the picked lessons' check questions, and remember them as asked (in the session, and in
    this request: `asked_now`, which the engine check goes by). `notice`: what the person sees (Claude Code only)."""
    global REPORT
    ids = {l["id"] for l in pick}
    state["asked"] = sorted(set(asked) | set(state.get("asked") or []) | ids)
    state["asked_now"] = sorted(set(state.get("asked_now") or []) | ids)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    lines = [head] + [f"{i}. {' '.join(l['check'].split())[:600]} → {l.get('file', '')}" for i, l in enumerate(pick, 1)]
    if not CLAUDE:
        lines.append(TELL.format(n=_n(len(pick), "production lesson")))
    out = {"decision": "block", "reason": "\n".join(lines)}
    if push:                  # hold the command instead: the agent runs it again
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                      "permissionDecisionReason": out["reason"]}}
    if notice and CLAUDE:
        out["systemMessage"] = notice
    emit(out)
    REPORT = report
    tell_codela([l["id"] for l in pick], "check")


def change_diff(root, changed, bases=None, most=FINISH_MAX_FILES):
    """This request's change to the production code files `changed`, as a git diff: against the commit the request
    started from (`base_of`, so what Claude committed meanwhile is in it), and new untracked files in full. "" without
    git."""
    files = sorted(changed)[:most]
    out = ""
    try:
        r = subprocess.run(["git", "diff", base_of(root, bases), "--", *files], cwd=root, capture_output=True, text=True,
                           timeout=5)
        out = r.stdout if r.returncode == 0 else ""
        r = subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "--", *files], cwd=root,
                           capture_output=True, text=True, timeout=5)
        new = [x.strip() for x in r.stdout.splitlines() if x.strip()] if r.returncode == 0 else []
    except Exception:
        return ""
    for rel in new:
        try:
            with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as f:
                lines = f.read(FINISH_MAX_CHARS).splitlines()
        except OSError:
            continue
        out += (f"diff --git a/{rel} b/{rel}\nnew file mode 100644\n--- /dev/null\n+++ b/{rel}\n"
                f"@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{x}\n" for x in lines))
        if len(out) >= FINISH_MAX_CHARS:
            break
    return out[:FINISH_MAX_CHARS]


def this_copy(root, diff):
    """{base, branch}: how Codela gets the repo as it is here, to read a change with the code around it: from GitHub at the commit this branch
    left the main branch at, with the branch's own code changes since on top (`branch`, left out when that's the change itself). {} without one."""
    base = main_base(root)
    if not base:
        return {}
    try:
        names = _git_out(root, "-c", "core.quotepath=off", "diff", "--name-only", "--no-renames", base)
        new = _git_out(root, "-c", "core.quotepath=off", "ls-files", "--others", "--exclude-standard")
        files = [f for f in dict.fromkeys(names.splitlines() + new.splitlines()) if CODE_EXT.search(f) and not NOT_CODE.search(f)]
        branch = change_diff(root, files, {root: base, BRANCH_KEY + root: branch_of(root)}, COPY_MAX_FILES) if files else ""
    except Exception:
        return {}
    return {"base": base, **({"branch": branch} if branch != diff else {})}


def post_verify(report, diff, ids, changed, copy=None):
    """Codela's re-check of the lessons it asked about, on the change as it is now."""
    return post_finish(report, diff, body={"diff": diff, "only": list(ids)[:STOP_AT_ONCE], "changed": bool(changed),
                                           "wait": True, **(copy or {})})


def post_finish(report, diff, body=None, asked=(), copy=None):
    """Codela's answer to "which lessons may this change repeat?" (the repo's report token, no redirects followed)."""
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):   # the change goes to api.usecodela.com and nowhere else
        def redirect_request(self, *a, **k):
            return None
    # "wait": this hook can ask again, so Codela may take the time to confirm what its quick screen flagged
    # "asked": what this request was already asked, so Codela neither judges it again nor counts it as a new question
    body = body or {"diff": diff, "wait": True, "asked": sorted(asked)[:50], **(copy or {})}
    req = urllib.request.Request(FINISH_API, data=json.dumps(body).encode(), method="POST", headers={
        "X-Codela-Report": report, "Content-Type": "application/json", "User-Agent": "codela-before-edit/1"})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=FINISH_TIMEOUT) as r:
        return json.loads(r.read(200000).decode() or "{}")


def finish_result(report, ticket):
    """Codela's answer to a check it was still confirming (the ticket it gave), or None while it isn't ready."""
    import urllib.parse
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    req = urllib.request.Request(FINISH_API + "?ticket=" + urllib.parse.quote(str(ticket)), method="GET", headers={
        "X-Codela-Report": report, "User-Agent": "codela-before-edit/1"})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=5) as r:
        if r.status != 200:
            return None
        return json.loads(r.read(200000).decode() or "{}")


def finish_answer(report, diff, post=None, done="lessons", asked=()):
    """Codela's lessons to ask for this change. Its quick screen answers at once when it flags nothing; when it flags
    something, Codela confirms it against the change first (several seconds) and this asks again until it has, for at
    most FINISH_WAIT seconds in all. `post` / `done`: the same for the re-check after the agent answered (its answer
    has "outcome")."""
    start = time.time()
    answer = within(post or (lambda: post_finish(report, diff, asked=asked)), FINISH_TIMEOUT + 1)
    ticket = answer.get("pending") if isinstance(answer, dict) else None
    while isinstance(ticket, str) and ticket and time.time() < min(start + FINISH_WAIT, DEADLINE):
        time.sleep(FINISH_POLL)
        got = within(lambda: finish_result(report, ticket), 6)
        if isinstance(got, dict) and done in got:
            return got
    return answer


def digest_of(diff):
    """The same change, the same digest, committed or not: git words a new file it doesn't know yet in its own way."""
    parts = re.split(r"(?m)^(?=diff --git )", diff)
    return hashlib.sha1("\0".join(sorted("\n".join(x for x in p.splitlines() if not x.startswith(("index ", "@@ ", "\\ ")))
                                         for p in parts)).encode()).hexdigest()


def engine_change(roots, state, empty=False, skip=()):
    """(report token, diff, its hash, copy) of this request's change to production code, in the first copy of the repo
    whose anchors.json turns Codela's check on (`finish_check`: "engine") and whose change isn't one of `skip` (hashes
    already checked); None when none turns it on or none changed. Only already checked ones: an empty hash. `empty`: an
    unchanged copy counts too, for the re-check: an agent that undid its risky edit leaves no change behind."""
    written = state.get("written") if isinstance(state.get("written"), dict) else {}
    since, bases, rest = state.get("since"), state.get("bases"), None
    for root in roots:
        anchors = read_state(os.path.join(root, ".codela", "anchors.json"))
        report = anchors.get("report") if isinstance(anchors.get("report"), str) else ""
        if anchors.get("finish_check") != "engine" or not report:
            continue
        changed = {r for r in confirm_writes(root, written.get(root), bases) + git_changed(root, since, bases)
                   if isinstance(r, str) and CODE_EXT.search(r) and not NOT_CODE.search(r)}
        diff = change_diff(root, changed, bases) if changed else ""
        digest = digest_of(diff)
        if diff.strip() and digest not in skip:
            return report, diff, digest, root
        if diff.strip() or empty:
            rest = rest or (report, "", digest if empty else "", root)
    return rest


def engine_pick(roots, state, push=False):
    """(lessons to ask [{id, check, file, story}], report token, the change's hash, copy) from Codela's check of this
    request's change (app/finish_check.py): the lessons whose mistake it makes. None when no copy turns it on or nothing
    changed; the lessons are None when the check couldn't answer (a stop then goes by the hook's own rule, a push goes
    through). Only here does code leave the machine."""
    change = engine_change(roots, state, skip=state.get("checked") or [])
    if not change:
        return None
    report, diff, digest, root = change
    if not diff:
        return [], report, "", root       # checked already, before a push
    asked = set(state.get("asked_now") or [])
    late = state.pop("late", None)        # this very change, still being read when a push stopped waiting for it: ask for that answer
    ticket = late.get("ticket") if isinstance(late, dict) and late.get("hash") == digest else None
    main = {"main": True} if on_main(root) else {}      # no pull request will count it, so Codela is told when it's pushed: once a request
    if main and push:
        main["push"] = hashlib.sha1(f"{root}|{state.get('since')}".encode()).hexdigest()[:16]
    answer = finish_answer(report, diff, post=(lambda: {"pending": ticket}) if ticket else
                           (lambda: post_finish(report, diff, asked=asked, copy={**this_copy(root, diff), **main})))
    if not isinstance(answer, dict) or not isinstance(answer.get("lessons"), list):
        if isinstance(answer, dict) and isinstance(answer.get("pending"), str):
            state["late"] = {"ticket": answer["pending"], "hash": digest}
        return None, report, digest, root
    pick = []
    for l in answer["lessons"]:
        if (isinstance(l, dict) and isinstance(l.get("id"), str) and isinstance(l.get("check"), str)
                and l["check"].strip() and l["id"] not in asked and len(pick) < STOP_AT_ONCE):
            pick.append({"id": l["id"], "check": l["check"], "file": str(l.get("file") or ""),
                         "story": " ".join(str(l.get("story") or "").split())[:200],
                         "rule": " ".join(str(l.get("rule") or "").split())[:200]})
    return pick, report, digest, root


def timeline(pick):
    """What the person sees when Codela's check stops Claude: each past mistake, when and where it happened, and the
    rule learned from it (from Codela's answer; nothing is made up here)."""
    lines = []
    for l in pick:
        if l.get("story"):
            lines.append(f"  • {l['story']}" + (f"\n    Learned: {l['rule']}" if l.get("rule") else ""))
    if not lines:
        return ""
    one = len(lines) == 1
    return (f"Codela · {AGENT}'s change may repeat " + ("a past mistake" if one else f"{len(lines)} past mistakes")
            + " in this repo:\n" + "\n".join(lines) + f"\n  Codela asked {AGENT} to check its change before finishing.")


def recheck(session, data):
    """The stop that follows Codela's questions: did Claude's correction take? Codela's check judges just the lessons it
    asked about on the change as it is now. Unchanged code is "kept" (no call); otherwise "corrected" or "still". One
    line for the person, never another block: the agent already had its say. Silent when nothing was asked, or the
    check can't answer."""
    path = done_path(session)
    state = read_state(path)
    pending = state.get("verify") if isinstance(state.get("verify"), dict) else {}
    ids = [i for i in pending.get("ids") or [] if isinstance(i, str)]
    if not ids:
        return ""
    state.pop("verify", None)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except OSError:
        pass
    change = engine_change([pending["root"] if isinstance(pending.get("root"), str) else repo_root(data)], state, empty=True)
    if not change:
        return ""
    report, diff, digest, root = change
    changed = digest != pending.get("hash")
    answer = finish_answer(report, diff, post=lambda: post_verify(report, diff, ids, changed, this_copy(root, diff) if changed else None), done="outcome")
    if not isinstance(answer, dict) or answer.get("outcome") not in ("corrected", "still", "kept"):
        return ""
    stories = pending.get("stories") if isinstance(pending.get("stories"), dict) else {}
    still = [i for i in answer.get("still") or [] if i in ids]
    about = lambda xs: "; ".join(stories[i] for i in xs if stories.get(i))   # noqa: E731
    if answer["outcome"] == "corrected":
        what = about(ids)
        return (f"Codela · Correction verified ✅ {AGENT} changed its code, and Codela's check no longer sees the past "
                "mistake" + (f" ({what})." if what else "."))
    if answer["outcome"] == "still":
        what = about(still)
        return (f"Codela · {AGENT} changed its code, but Codela's check says it may still repeat the past mistake"
                + (f" ({what})" if what else "") + ". Worth a look before you merge.")
    what = about(ids)
    return (f"Codela · {AGENT} left its code as it was after Codela's question" + (f" ({what})" if what else "")
            + ": it judged the past mistake doesn't apply. Worth a look before you merge.")


class Look:
    """Which lessons is the change about, while it's being written (app/on_topic.py)? When something was written, a process of its own sends
    what's new since the last look to Codela and leaves the answer in a file; the agent gets it with its next step. So no step waits, and a
    file's lessons aren't listed when it's opened, which was about the change one time in eleven (evals/real-use). A short task is over before
    the first answer (in evals/on-topic's lab every one was, and repeated the mistake): then the finish or the push, which waits for the check
    of the change anyway, hands them over (`late_lessons`). Where Codela isn't reached, can't look today, or the team took the check at the end
    out (`finish_entry`), `on` is False and the list stays."""

    def __init__(self, session, root, anchors, project):
        self.path = os.path.join(tempfile.gettempdir(), "codela-look-" + hashlib.sha1(f"{session}:{root}".encode()).hexdigest())
        self.root, self.report, self.state = root, str(anchors.get("report") or ""), read_state(self.path)
        done = read_state(done_path(session))
        self.since, self.bases, self.written = done.get("since"), done.get("bases"), (done.get("written") or {}).get(root) or []
        if self.state.get("request") != self.since:      # a new request: looks count afresh
            self.state.update(request=self.since, n=0)
        self.out = self.state.setdefault("out", {})      # looks not answered yet: number -> when they began
        self.on = (anchors.get("finish_check") == "engine" and self.report.startswith("cdc_") and finish_entry(project)
                   and read_state(live_path(session, project)).get("reach") is True
                   and time.time() - float(self.state.get("off") or 0) > LOOK_OFF_S)

    def save(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.state, f)

    def ready(self, had):
        """The lessons the finished looks found, but for the ones the agent already `had`."""
        found = {}
        for n, at in list(self.out.items()):
            path = f"{self.path}.{n}.answer"
            if not os.path.exists(path):
                if time.time() - at > LOOK_WAIT_S + 30:
                    del self.out[n]
                continue
            about = read_state(path).get("about")
            os.remove(path)
            del self.out[n]
            if not isinstance(about, list):
                self.state["off"], self.on = time.time(), False
            for l in about or []:
                if isinstance(l, dict) and isinstance(l.get("id"), str) and l["id"] not in had and str(l.get("summary") or "").strip():
                    found[l["id"]] = l
        self.save()
        return list(found.values())

    def after_summary(self, shown):
        """Claude Code summarised the conversation since the last look (`shown`: `shown_state`): what the looks told the agent is gone from what it
        has in front of it, so what this request wrote is looked at again from the start."""
        if self.state.get("summed") != shown.get("summed"):
            self.state.update(summed=shown.get("summed"), sent=[], dirty=True)

    def new_parts(self, piece):
        """What was written since the last look, as a diff: `piece`, the edit about to be made, and each changed file with a changed line no look
        has seen yet."""
        files = {r for r in confirm_writes(self.root, self.written, self.bases) + git_changed(self.root, self.since, self.bases)
                 if isinstance(r, str) and CODE_EXT.search(r) and not NOT_CODE.search(r)}
        parts = [x for p in [piece] + (re.split(r"(?m)^(?=diff --git )", change_diff(self.root, files, self.bases)) if files else []) for x in in_parts(p)]
        seen, out = set(self.state.get("sent") or []), ""
        for p in parts:
            lines = code_lines([x[1:] for x in p.splitlines() if x[:1] in "+-" and x[:3] not in ("+++", "---")])
            new = {hashlib.sha1(x.strip().encode()).hexdigest()[:10] for x in lines if x.strip()} - seen
            if new and (not out or len(out) + len(p) <= LOOK_CHARS):      # what doesn't fit isn't marked as sent: it goes with the next look
                out += p
                seen |= new
        self.state["sent"] = sorted(seen)[:20000]
        return out

    def start(self, piece, wrote, had, last=False):
        """Look now? Only when something was written since the last look, one at a time and not too often; the `last` one, when the agent is about
        to finish, right away. `wrote`: this step writes something."""
        now, st = time.time(), self.state
        st["dirty"] = bool(st.get("dirty") or wrote)
        due = last or not self.out and now - float(st.get("at") or 0) >= LOOK_GAP_S and int(st.get("n") or 0) < LOOKS_A_REQUEST
        if self.on and st["dirty"] and due:
            diff = self.new_parts(piece)
            if diff:
                n = str(int(st.get("last") or 0) + 1)
                fd, job = tempfile.mkstemp(prefix="codela-job-")      # only this person can read it, and it's gone once it's read
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"report": self.report, "diff": diff, "shown": sorted(had)[:200], "answer": f"{self.path}.{n}.answer"}, f)
                subprocess.Popen([sys.executable, os.path.abspath(__file__), "--look", job], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
                self.out[n] = now
                st.update(last=n, at=now, n=int(st.get("n") or 0) + 1)
            st["dirty"] = bool(wrote and not piece and not last)      # a command's own writes are only there once it ran
        self.save()


def shown_path(session, root):
    return os.path.join(tempfile.gettempdir(), "codela-" + hashlib.sha1(f"{session}:{root}".encode()).hexdigest())


def about_lines(about):
    return [f"- [{l.get('severity', '')}] {' '.join(l['summary'].split())} → {l.get('file', '')}" for l in about]


def late_lessons(session, project, roots):
    """The agent is about to finish or push: a last look at what no look has seen yet, started now. Gives back a function that waits for the
    answers still out and returns (the lessons the agent hasn't had, which it now counts as shown; Codela's report token). Once a request."""
    looks, done = [], read_state(done_path(session))
    for root in dict.fromkeys(roots) if done.get("told_late") != done.get("since") else ():
        anchors, state = read_state(os.path.join(root, ".codela", "anchors.json")), shown_state(shown_path(session, root))
        look, had = Look(session, root, anchors, project), set(state.get("listed") or []) | set(state.get("lessons") or [])
        look.after_summary(state)
        if look.on:
            look.start("", True, had, last=True)
            looks.append((look, had, root))

    def collect():
        about = {}
        for look, had, root in looks:
            while look.out and time.time() < DEADLINE - 3 and not all(os.path.exists(f"{look.path}.{n}.answer") for n in look.out):
                time.sleep(0.3)
            new = look.ready(had)
            if new:
                state = shown_state(shown_path(session, root))
                with open(shown_path(session, root), "w", encoding="utf-8") as f:
                    json.dump({**state, "listed": sorted(set(state.get("listed") or []) | {l["id"] for l in new})}, f)
                about.update({l["id"]: l for l in new})
        if about:
            state = read_state(done_path(session))
            with open(done_path(session), "w", encoding="utf-8") as f:
                json.dump({**state, "told_late": state.get("since")}, f)
        return list(about.values()), looks[0][0].report if looks else ""
    return collect


def ask_codela(url, report, body=None, timeout=10):
    """One question to Codela with the repo's report token (no redirects followed): its answer, a dict."""
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), method="GET" if body is None else "POST", headers={
        "X-Codela-Report": report, "Content-Type": "application/json", "User-Agent": "codela-before-edit/1"})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=timeout) as r:
        return json.loads(r.read(200000).decode() or "{}")


def look_and_leave(job):
    """The process of its own (`Look.start`): sends the change, waits for the answer and leaves it for the agent's next step."""
    with open(job, encoding="utf-8") as f:
        j = json.load(f)
    os.remove(job)
    end, about = time.time() + LOOK_WAIT_S, None
    try:
        got = ask_codela(LOOK_API, j["report"], {"diff": j["diff"], "shown": j["shown"]})
        ticket = got.get("pending")
        while isinstance(ticket, str) and time.time() < end:
            time.sleep(2)
            got = ask_codela(LOOK_API + "?ticket=" + re.sub(r"\W", "", ticket), j["report"])
            if "about" in got:
                break
        about = got.get("about")
    except Exception:
        pass
    with open(j["answer"] + ".new", "w", encoding="utf-8") as f:
        json.dump({"about": about}, f)
    os.replace(j["answer"] + ".new", j["answer"])


def in_parts(part):
    """One file's diff in pieces a look can carry (LOOK_CHARS), each with the file's name."""
    if len(part) <= LOOK_CHARS:
        return [part]
    head, at, rest = part.partition("\n@@")
    out, now = [], ""
    for line in (at.lstrip("\n") + rest).splitlines(True):
        if now and len(head) + len(now) + len(line) + 1 > LOOK_CHARS:
            out.append(f"{head}\n{now}")
            now = "@@ -1 +1 @@\n"
        now += line[:LOOK_CHARS // 2]
    return out + [f"{head}\n{now}"]


def ignored(root, rel):
    """Does the repo tell git to ignore this file (a local settings file, say)? What it ignores never leaves the computer; also when git can't say."""
    try:
        return subprocess.run(["git", "check-ignore", "-q", "--", rel], cwd=root, capture_output=True, timeout=3).returncode != 1
    except Exception:
        return True


def piece_of(tool, args, root, rel):
    """The edit about to be made, as a diff: git doesn't know it yet. "" for a shell command or a patch, whose writes git shows at the next step."""
    pairs = {"Edit": lambda: [(args.get("old_string"), args.get("new_string"))], "Write": lambda: [("", args.get("content"))],
             "NotebookEdit": lambda: [("", args.get("new_source"))],
             "MultiEdit": lambda: [(e.get("old_string"), e.get("new_string")) for e in args.get("edits") or [] if isinstance(e, dict)]}.get(tool)
    if not pairs or not rel or not CODE_EXT.search(rel) or NOT_CODE.search(rel) or ignored(root, rel):
        return ""
    out = f"diff --git a/{rel} b/{rel}\n--- a/{rel}\n+++ b/{rel}\n"
    for old, new in pairs():
        a, b = str(old or "").splitlines(), str(new or "").splitlines()
        had, has = {x.strip() for x in a}, {x.strip() for x in b}
        out += f"@@ -1,{len(a)} +1,{len(b)} @@\n" + "".join(f"-{x}\n" for x in a if x.strip() not in has) \
            + "".join(f"{' ' if x.strip() in had else '+'}{x}\n" for x in b)
    return out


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


def live_path(session, root):
    return os.path.join(tempfile.gettempdir(), "codela-live-" + hashlib.sha1(f"{session}:{root}".encode()).hexdigest())


def live_problems(data, root, started):
    """(lines for the briefing, ids told): open production problems Codela found that this copy of the repo doesn't have
    yet. Asked at most every LIVE_EVERY_S per session, within LIVE_TIMEOUT; each problem told once per session. An agent
    session started before Codela wrote the problem into the repo (or in a copy nobody pulled) never heard of it: the
    owner got Codela's email about a new problem one night and their open Claude Code session said nothing (Dec 2026)."""
    if not REPORT.startswith("cdc_"):
        return [], []
    session = str(data.get("session_id") or "")
    state_path = live_path(session, root)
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
    state["reach"] = isinstance(problems, list)      # Codela answers from here: it can look at what's written (Look)
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    if not isinstance(problems, list):
        return [], []
    problems = [p for p in problems[:6] if isinstance(p, dict) and isinstance(p.get("id"), str) and TASK_ID.match(p["id"])
                and isinstance(p.get("line"), str) and p["line"].strip()]
    known = set(state["local"]) | set(state.get("told") or [])
    new = [p for p in problems if p["id"] not in known]
    here = []      # ones the agent read about in .codela/lessons.md: only what that file can't know, once each
    for p in problems:
        if p["id"] in state["local"] and p["id"] not in (state.get("noted") or []):
            note = whose(p, root, only_if_it_matters=True)
            if note:
                here.append(f"- Codela task {p['id']}, from the open problems in .codela/lessons.md: {note}.")
                state["noted"] = sorted(set(state.get("noted") or []) | {p["id"]})
    if here:
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(state, f)
    if not new:
        return here, []
    state["told"] = sorted(set(state.get("told") or []) | {p["id"] for p in new})
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    one = len(new) == 1
    lines = [f"Codela found {'a new production problem' if one else f'{len(new)} new production problems'} in this "
             "repo since this copy of it was last updated (not in .codela/lessons.md here yet):"]
    for p in new:
        what = " ".join(p["line"].split())[:300]
        note = whose(p, root)
        lines.append(f"- {what} (Codela task {p['id']}" + (", not confirmed yet" if p.get("kind") == "look" else "") + ")" + (f": {note}" if note else ""))
    how = (f"`python3 .codela/lessons_for.py --fix {new[0]['id'] if one else '<id>'}` prints the full task"
           if os.path.exists(os.path.join(root, ".codela", "lessons_for.py"))
           else "`git pull` brings the full task into .codela/fixes/<id>.md")
    lines.append(f"Whatever the person asks, tell them about {'it' if one else 'them'} in a line or two at the start of "
                 "your reply, then do what they asked. Say it once, not in every reply. Fix one only when they ask (and "
                 f"one not confirmed yet: look into it first, and change no code until they agree): {how}.")
    return lines + here, [p["id"] for p in new]


AGENT_AUTHOR = re.compile(r"claude|codex|cursor|copilot|devin|jules|gemini|\bbot\b|\[bot\]", re.I)
NOBODY_H = 4      # a problem open this long that nobody started on


def whose(p, root, only_if_it_matters=False):
    """What this person's agent should know beside the problem itself: that a teammate's agent is on it already, that it came from this person's own
    change, or whose change it was. All but the first from this copy's own Git: Codela isn't told who anybody is. `only_if_it_matters`: only the
    first two."""
    on = p.get("on_it") if isinstance(p.get("on_it"), dict) else None
    if on:
        m = int(on.get("minutes") or 0)
        since = f"{m} minutes ago" if 2 <= m < 90 else f"{round(m / 60)} hours ago" if m >= 90 else "just now"
        return (f"somebody on the team is already fixing it (pull request #{int(on['pr'])})" if on.get("pr") else
                f"somebody on the team started fixing it {since}") + ". Say so, and don't start a second fix"
    sha, pr = str(p.get("sha") or ""), f" (#{int(p['pr'])})" if str(p.get("pr") or "").isdigit() else ""
    if re.match(r"^[0-9a-f]{7,40}$", sha):
        mail, _, name = _git_out(root, "log", "-1", "--format=%ae%n%an", sha).partition("\n")
        me, my_name = _git_out(root, "config", "user.email"), _git_out(root, "config", "user.name")
        if mail and (mail == me or name and name == my_name) and not AGENT_AUTHOR.search(f"{mail} {name}"):
            return f"it came from this person's own change{pr}, so offer to fix it"
        if only_if_it_matters:
            return ""
        if name and not AGENT_AUTHOR.search(f"{mail} {name}"):
            who = " ".join(name.split())[:40]
            return f"it came from {who}'s change{pr}" + (f", and nobody has started on it in {int(p['hours'])} hours" if int(p.get("hours") or 0) >= NOBODY_H else "")
    return f"nobody has started on it in {int(p['hours'])} hours" if int(p.get("hours") or 0) >= NOBODY_H and not only_if_it_matters else ""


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


def pending_dir(session):
    """Where what a tool call brought up waits for the moment the agent takes added context: Gemini CLI's next AfterTool,
    Antigravity's next PreInvocation (one file each: tools run at once)."""
    return os.path.join(tempfile.gettempdir(), "codela-pending-" + hashlib.sha1(session.encode()).hexdigest())


def keep(session, text):
    os.makedirs(pending_dir(session), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f"{time.time():.6f}-", suffix=".tmp", dir=pending_dir(session))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.rename(tmp, tmp[:-4] + ".txt")      # whole or not there: another call may be handing over right now


def take(session):
    """What was kept, in order, each once."""
    folder, texts = pending_dir(session), []
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if not name.endswith(".txt"):
            continue
        mine = os.path.join(folder, name[:-4] + f".{os.getpid()}")
        try:
            os.rename(os.path.join(folder, name), mine)   # taken by this call: never handed over twice
            with open(mine, encoding="utf-8") as f:
                texts.append(f.read())
            os.remove(mine)
        except OSError:
            continue
    return texts


def emit(out):
    """Write the hook's answer, in the words of the agent that runs it (Claude Code's and Codex's, Gemini CLI's or
    Antigravity's)."""
    global ANSWERED
    if AGENT == "Gemini":
        said_to = out.pop("hookSpecificOutput", None) or {}
        if said_to.get("permissionDecision") == "deny":
            out.update(decision="deny", reason=said_to.get("permissionDecisionReason", ""))
        elif said_to.get("hookEventName") == "UserPromptSubmit":
            out["hookSpecificOutput"] = {"hookEventName": "BeforeAgent",
                                         "additionalContext": said_to.get("additionalContext", "")}
        elif said_to.get("additionalContext"):
            keep(SESSION, said_to["additionalContext"])
        if not out:
            return
    if AGENT == "Antigravity":
        said_to = out.get("hookSpecificOutput") or {}
        if said_to.get("additionalContext"):
            keep(CONVERSATION, said_to["additionalContext"])
        if said_to.get("permissionDecision") == "deny":
            out = {"decision": "deny", "reason": said_to.get("permissionDecisionReason", "")}
        elif out.get("decision") == "block":
            out = {"decision": "continue", "reason": out.get("reason", "")}
        else:
            return
    sys.stdout.write(json.dumps(out))
    sys.stdout.flush()
    ANSWERED = True


def hand_over(session):
    """Gemini CLI, after a tool ran: what the calls before it brought up, once each."""
    texts = take(session)
    if texts:
        sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "AfterTool",
                                                            "additionalContext": "\n".join(texts)}}))
        sys.stdout.flush()


def inject(conversation):
    """Antigravity, about to call the model: what the request and the tool calls before it brought up, once each."""
    global ANSWERED
    texts = take(conversation)
    if texts:
        sys.stdout.write(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": "\n".join(texts)}}]}))
        sys.stdout.flush()
        ANSWERED = True


def from_antigravity(data):
    """What Antigravity sends, as Claude Code would have sent it; None when there's nothing for Codela in it."""
    event = data["hookEventName"]
    # A helper agent has a conversation of its own inside the person's: one request, but its lessons go to it.
    helper = bool(data.get("rootConversationId")) and data["rootConversationId"] != data.get("conversationId")
    out = {"session_id": SESSION, "cwd": data.get("cwd") or os.getcwd(), "hook_event_name": event}
    if event == "PreInvocation":         # 0: the first model call after the person wrote (not after a Stop's question)
        if helper or data.get("invocationNum"):
            return None
        return dict(out, hook_event_name="UserPromptSubmit", prompt=str(data.get("lastUserInput") or ""))
    if event == "Stop":                  # never when the person stopped it, or it failed or ran out of quota
        if helper or data.get("terminationReason") != "NO_TOOL_CALL" or data.get("fullyIdle") is False:
            return None
        return dict(out, stop_hook_active=bool(data.get("continuationActive")))
    call = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
    tool, args = ANTIGRAVITY_TOOLS.get(call.get("name") or ""), call.get("args")
    if event != "PreToolUse" or not tool or not isinstance(args, dict):
        return None
    arg = lambda *names: next((str(args[n]) for n in names if args.get(n)), "")  # noqa: E731
    path = re.sub(r"^file://", "", arg("Path", "AbsolutePath", "TargetFile"))
    if tool == "Bash":
        if args.get("Cwd"):
            out["cwd"] = os.path.join(out["cwd"], str(args["Cwd"]))
        given = {"command": arg("CommandLine")}
    elif tool == "Write":
        given = {"file_path": path, "content": arg("Content", "CodeContent")}
    elif tool == "Edit":
        given = {"file_path": path, "old_string": arg("Target", "TargetContent"),
                 "new_string": arg("Replacement", "ReplacementContent")}
    else:
        given = {"file_path": path}
    return dict(out, tool_name=tool, tool_input=given)


def from_gemini(data):
    """What Gemini CLI sends, as Claude Code would have sent it."""
    global AGENT
    AGENT = "Gemini"
    data = dict(data, hook_event_name=GEMINI_EVENTS[data["hook_event_name"]])
    if data["hook_event_name"] == "UserPromptSubmit":
        prompt = str(data.get("prompt") or "").split(GEMINI_FILES, 1)[0]
        return dict(data, prompt=prompt)
    if data["hook_event_name"] == "PreToolUse":
        data["tool_name"] = GEMINI_TOOLS.get(data.get("tool_name") or "", "")
        args = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
        if data["tool_name"] == "Bash" and args.get("dir_path"):   # the folder it runs the command in
            data["cwd"] = os.path.join(data.get("cwd") or os.getcwd(), str(args["dir_path"]))
    return data


def main():
    started = time.time()
    data = json.load(sys.stdin)
    event = data.get("hook_event_name") or ""
    global SESSION
    SESSION = str(data.get("session_id") or "")
    if "hookEventName" in data and "conversationId" in data:
        return antigravity(data, started)
    if event == "AfterTool":
        hand_over(SESSION)
        return
    if event in GEMINI_EVENTS:
        data = from_gemini(data)
    handle(data, started)


def antigravity(data, started):
    global AGENT, CLAUDE, SESSION, CONVERSATION
    AGENT, CLAUDE = "Antigravity", False         # no lines for the person: its terminal app never showed one
    CONVERSATION = str(data.get("conversationId") or "")
    SESSION = str(data.get("rootConversationId") or CONVERSATION)
    try:
        known = from_antigravity(data)
        if known:
            handle(known, started)
    finally:
        if data["hookEventName"] == "PreInvocation":
            inject(CONVERSATION)
        if not ANSWERED:
            sys.stdout.write("{}")


def handle(data, started):
    """One moment, in Claude Code's words whichever agent it came from."""
    global REPORT, FACTS_AS_OF, TRANSCRIPT
    TRANSCRIPT = str(data.get("transcript_path") or "")
    event = data.get("hook_event_name") or ""
    if event == "Stop":
        finish(data)
        return
    if event == "UserPromptSubmit":
        if NOTICE.match(str(data.get("prompt") or "")) or SPOKEN.match(str(data.get("prompt") or "")):
            return          # Claude Code's own notice (a background task finished…), not the person asking something
        if str(data.get("prompt") or "").lstrip().startswith((ENGINE_HEAD, LATE_HEAD[:23])):
            return          # the finish check's own question, which Gemini CLI and OpenCode send back as a message
        root = repo_root(data)
        try:
            new_request(SESSION, [root])   # the request's start, for the check before it finishes
        except Exception:
            pass
        try:
            os.remove(told_path(SESSION))   # a new request: what Codela does is counted afresh
        except OSError:
            pass
        try:
            note_fix(SESSION, FIX_REF.findall(str(data.get("prompt") or "")))   # a fix task the request names (the dashboard's links)
        except Exception:
            pass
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
    command = spelled_out(str(command))
    try:
        note_fix(SESSION, fix_written(args, command))
    except Exception:
        pass
    if tool in ("Bash", "apply_patch"):
        try:
            if tool == "Bash" and pushes(command) and before_push(data, command, cwd):
                return
        except Exception:
            pass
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
    wrote_code = code_written(tool, patch, command, written, root, cwd)
    try:   # what this session changed, for the check before it's pushed or finishes
        note_done(session, root, wrote_code)
    except Exception:
        pass
    look = Look(session, root, anchors, project)
    if not rels and not wide and not fact_rels and not look.on:
        return
    state_path = shown_path(session, root)
    state = shown_state(state_path)
    look.after_summary(state)
    seen_files, seen = set(state.get("files") or []), set(state.get("lessons") or [])
    listed_before, seen_facts = set(state.get("listed") or []), set(state.get("facts") or [])
    new_facts = [r for r in fact_rels if r not in seen_facts]   # each file's production facts once per session
    wide = [l for l in wide if l.get("id") not in seen][:SHOW_AT_ONCE]
    had, about = seen | listed_before, []
    try:      # the lessons what's being written is about, when Codela can look at it
        about = look.ready(had)
        look.start(piece_of(tool, args, root, wrote_code[0]) if wrote_code and look.on else "",
                   bool(wrote_code) or tool == "Bash" and bool(WRITES.search(command) or INTERPRETER.search(command)), had | {l["id"] for l in about})
    except Exception:
        look.on = False
    # Else a file's lessons once per session, the first time the agent opens or changes it: one line each, as background.
    new_files = [r for r in rels if r not in seen_files] if not look.on else []
    lessons = []
    for rel in new_files:
        lessons += [l for l in by_file[rel] if l not in lessons and l.get("id") not in listed_before]
    listed, more = lessons[:LIST_AT_MOST], len(lessons) - LIST_AT_MOST
    if not listed and not wide and not new_facts and not about:
        return
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump({"files": sorted(seen_files | set(new_files)),
                   "lessons": sorted(i for i in seen | {l.get("id") for l in wide} if i),
                   "listed": sorted(i for i in listed_before | {l.get("id") for l in listed + about} if i),
                   "facts": sorted(seen_facts | set(new_facts)), "before": state.get("before") or [],
                   "upto": state.get("upto"), "summed": state.get("summed")}, f)
    lines = []
    if about:
        lines.append("Codela read what you're writing. This repo learned " + ("something" if len(about) == 1 else "these things") + " in production "
                     "about it: check that your change follows " + ("it" if len(about) == 1 else "them") + " (the file has the evidence and ways to fix it):")
        lines += about_lines(about)
    if wide:
        lines.append("Codela: your team's own rules that name code this uses (follow the ones that apply; the file each one "
                     "points to has the details):")
        lines += [f"- [{l.get('severity', '')}] {l.get('summary', '')} → {l.get('file', '')}" for l in wide]
    if listed:
        whose = ("your team's rules and production lessons" if any(l.get("imported") for l in listed)
                 else "what this repo learned in production")
        lines.append(f"Codela, for background: {whose} about {', '.join(new_files)}. Most won't be about your change; when "
                     "one is, follow it (its file has the evidence and ways to fix it):")
        lines += [f"- [{l.get('severity', '')}] {short(l.get('summary', ''))} → {l.get('file', '')}{also_at(l)}"
                  for l in listed]
        if more > 0:
            how = (f"python3 .codela/lessons_for.py {' '.join(new_files)}" if os.path.exists(os.path.join(
                root, ".codela", "lessons_for.py")) else ".codela/lessons.md")
            lines.append(f"({more} more; `{how}` lists them all.)")
    if new_facts:
        lines.append(facts_text(new_facts, facts))
    emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "\n".join(lines)}})
    if about:
        tell_codela([l["id"] for l in about], "about")
    if wide or listed or new_facts:
        tell_codela([l.get("id") for l in wide + listed if l.get("id")], "read", new_facts)


def short(text):
    """A lesson's rule for a one-line listing: whole up to SHORT_CHARS, else cut at the next word."""
    text = " ".join(str(text or "").split())
    if len(text) <= SHORT_CHARS:
        return text
    cut = text.find(" ", SHORT_CHARS)
    return text if cut == -1 else text[:cut].rstrip(",;:") + "…"


def also_at(l):
    """Where Codela found a lesson's mistake still in existing code (anchors "elsewhere", private repos only)."""
    places = [f"`{p}`" for p in l.get("elsewhere") or [] if isinstance(p, str) and p][:3]
    return (f" (still made at {', '.join(places)}: tell the person and ask before changing it there)") if places else ""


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


def edit_delta(old, new):
    """The lines an edit really changes: those of `old` that `new` no longer has, and those of `new` that `old` didn't.
    The unchanged lines an agent quotes around its change to place it aren't the change."""
    a, b = str(old or "").splitlines(), str(new or "").splitlines()
    had, has = {x.strip() for x in a}, {x.strip() for x in b}
    return [x for x in a if x.strip() not in has] + [x for x in b if x.strip() not in had]


def changed_text(tool, args, command):
    """What the agent is about to write (or run), to match lessons' code words against: for an edit, the code lines it
    really changes. Not the unchanged lines quoted around them, and not comments: changing a comment that names a
    lesson's function paused the edit with that lesson, and the lines quoted for context matched lessons about code
    the edit left alone (a review of the hook, Dec 18, 2026)."""
    if tool == "Edit":
        return "\n".join(code_lines(edit_delta(args.get("old_string"), args.get("new_string"))))
    if tool == "MultiEdit":
        return "\n".join(ln for e in args.get("edits") or [] if isinstance(e, dict)
                         for ln in code_lines(edit_delta(e.get("old_string"), e.get("new_string"))))
    if tool == "Write":
        return "\n".join(code_lines(str(args.get("content") or "").splitlines()))
    if tool == "NotebookEdit":
        return "\n".join(code_lines(str(args.get("new_source") or "").splitlines()))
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
    tally(ids or (), how)
    if not (ids or facts or problems):
        return
    post_codela({"lesson_ids": ids, "how": how, **({"facts": list(facts)[:5]} if facts else {}),
                 **({"problems": list(problems)[:5]} if problems else {})})


def post_codela(body):
    """POST a report to Codela's agent-events: with the Codela key if one is set, the repo's report token otherwise. True once
    Codela took it (a refusal raises)."""
    key = os.environ.get("CODELA_KEY", "")
    if not (key or REPORT or os.environ.get("CLAUDE_CODE_REMOTE")):
        return False
    import urllib.request
    headers = {"Content-Type": "application/json", "User-Agent": "codela-before-edit/1"}
    if key:
        headers["X-Codela-Key"] = key
    if REPORT.startswith("cdc_"):
        headers["X-Codela-Report"] = REPORT
    req = urllib.request.Request(API, data=json.dumps(body).encode(), headers=headers, method="POST")

    class NoRedirect(urllib.request.HTTPRedirectHandler):   # the key goes to api.usecodela.com and nowhere else
        def redirect_request(self, *a, **k):
            return None
    urllib.request.build_opener(NoRedirect).open(req, timeout=2).close()
    return True


if __name__ == "__main__":
    try:
        look_and_leave(sys.argv[2]) if sys.argv[1:2] == ["--look"] and len(sys.argv) == 3 else main()
    except Exception:
        pass
    sys.exit(0)
