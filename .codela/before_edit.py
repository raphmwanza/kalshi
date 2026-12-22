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
severe first: answer each from your diff, fix what's a no. A lesson that wasn't briefed is asked only when the change's
code lines (comments and blank lines left out) contain its code words: never just because it's about the file. Once per session; never while it's already finishing
because of a Stop hook (stop_hook_active), never for tests or docs only. It decides from this session's state and git
alone (no network); like every showing, the lesson ids asked about are then counted.

A file can have many lessons; the hook shows the few (SHOW_AT_ONCE) whose code words (`keys` in anchors.json) appear in
what's being changed, then the most severe, and says how many more there are. When the agent first reads a file, its
other lessons follow in one short line each (LIST_AT_MOST in all), since a read has no change to match. A lesson that
matches a later edit is still shown then in full, even if the file was read earlier. Each lesson is shown once per
session, and again when Claude Code has summarised the conversation since (shown_state). Nothing here changes your
code or blocks more than one edit per file.
A new file (or one no lesson is about) has no lessons of its own, yet new code often repeats a mistake made elsewhere:
when the agent writes code there, the lessons about other files whose code words it uses (SHOW_RELATED at most) are
added as context, never a pause.
In Claude Code the person sees it too, in one short line, without anything to install: what the briefing gave Claude,
an edit paused and why, and when Claude finishes a request, what Codela did on it (lessons shown, edits paused, checks
asked, production numbers), only when there's more than the briefing already said. Counted from this session's own
state, never guessed; never "prevented" or "followed". Nothing when Codela did nothing. Codex gets no such line (its
hook format isn't Claude Code's), nor does Antigravity: there the finish check asks the agent to say it (TELL).
Gemini CLI runs it too (.gemini/settings.json: BeforeTool, AfterTool, BeforeAgent, AfterAgent), with the same lessons,
pauses and questions, and the person sees the same lines. OpenCode does through Codela's plugin for it
(.opencode/plugin/codela.js), which speaks Claude Code's words and says who it is (CODELA_AGENT). Google Antigravity (its
app, terminal and editor) runs it from .agents/hooks.json (PreInvocation, PreToolUse, Stop).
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
MESSAGE_ARG = re.compile(r"""(?:^|\s)(?:-m|--message|--body|--title|--notes|-F)(?:\s+|=)("(?:[^"\\]|\\.)*"|'[^']*')""")
NOT_A_FILE = re.compile(r"\d*>>?\s*/dev/null\b|\d*>&\s*\d+|&>\s*/dev/null\b")
HEREDOC = re.compile(r"""<<-?\s*(['"]?)([A-Za-z_][A-Za-z0-9_]*)\1""")
# A here-document fed to one of these is a script (code that may write files), not message text.
QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")   # quoted text in a shell command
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
STOP_STEMS = {stem(w) for w in STOP}


def page_words(page):
    """What a person calls a page: its path's last real segment ("GET /api/dashboard" → dashboard, "POST
    /hooks/github-app" → github), never ids, parameters or generic words. The whole path matched too loosely: "admin"
    in a request pulled in /api/admin/drill."""
    path = str(page or "").split()[-1] if page else ""
    parts = [p for p in path.split("/") if p and p[0] not in "<{:*" and not p.isdigit()]
    return {w for w in words_of(parts[-1]) if len(w) >= 5} - GENERIC_STEMS if parts else set()


TOPIC_SLACK = 1   # one other word allowed between a topic's words in the request ("deploy webhook checks")
# Only words that never name anything: in a topic said together, "fix" in "fix tasks" or "new" in "new files" counts.
LIGHT = set("""a an the and or but if then else of to in on at by for with from into onto as is are was were be been
being it its this that these those there here we you they i he she them our your their my me us do does did not no can
could should would will just also very so such any all each every some much than""".split())


def phrase_words(text):
    """A topic's or a request's words in order for saying a topic together: only LIGHT words dropped."""
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text or ""))
    return [stem(w) for w in re.split(r"[^A-Za-z0-9]+", text.lower()) if len(w) >= 3 and not w.isdigit()
            and w not in LIGHT]


def together(tw, seq):
    """The request says all of a topic's words close together (within len + TOPIC_SLACK words), not scattered."""
    at = [i for i, w in enumerate(seq) if w in tw]
    for a in at:
        have = set()
        for b in at:
            if b >= a and b - a < len(tw) + TOPIC_SLACK:
                have.add(seq[b])
        if have >= tw:
            return True
    return False


def topic_score(topics, seq):
    """How clearly a request (`seq`: its phrase_words) names what a lesson is about: the words of each topic of two
    words or more it says close together, one of them more than a common word. One-word topics ("lessons",
    "dashboard") and words scattered through the request matched almost anything: "…we bring up the most important
    lesson… let it react" got three lessons about fix tasks, snapshots and merge checks (the owner's own session,
    Dec 16, 2026)."""
    n, have = 0, set(seq)
    for t in topics or []:
        tw = set(phrase_words(t))
        if len(tw) >= 2 and tw <= have and tw - STOP_STEMS - GENERIC_STEMS and together(tw, seq):
            n += len(tw)
    return n


def named_code(lesson, prompt):
    """How many of a lesson's code-shaped words (snake_case, dotted, camelCase, a route, CONSTANT) a request names.
    Plain-word keys ("about", "start") said nothing about what was asked."""
    return score({"keys": [k for k in lesson.get("keys") or [] if isinstance(k, str) and CODE_SHAPE.search(k)]}, prompt)


# What Claude Code itself puts in a turn (a background task finished, a slash command's output): not a request.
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
    seen, seen_facts = set(state.get("lessons") or []), set(state.get("facts") or [])
    asked, seq = words_of(prompt), phrase_words(prompt)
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
    holders, grep = {}, {}
    for lid, (l, _) in lessons.items():
        for k in set(l.get("keys") or []):
            holders.setdefault(k, set()).add(lid)
    count = {k: len(v) for k, v in holders.items()}
    for lid, (l, where) in lessons.items():
        if lid in seen:
            continue
        # The request must point at the lesson's code: one of its files, or one of its specific code words
        # (strong_hits). A topic said in the request only orders them. Topics alone used to brief: on SigNoz (Dec 18,
        # 2026, 120 real requests) 68 got a briefing and 3 of a sampled 30 lessons were relevant; with only each
        # change's title as the request, 35 did, and 2 of the 19 judged. A topic names a feature ("infra monitoring"),
        # and a lesson in that feature is rarely about the change at hand.
        sc = 2 * len(strong_hits(l, prompt, root, count, set(), grep)) + 3 * bool(where & set(named))
        if sc > 0:
            sc += topic_score(l.get("topics"), seq)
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
                   "current": [l["id"] for l in pick if l.get("id")],   # this request's (new_request clears it)
                   "recalled": [i for i in state.get("recalled") or [] if isinstance(i, str)],
                   "upto": state.get("upto")}, f)
    reply = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "\n".join(out)}}
    if CLAUDE:
        bits = ([_n(len(pick), "production lesson")] if pick else []) + \
               ([f"production numbers for {_n(len(lines_facts), 'page')}"] if lines_facts else []) + \
               ([_n(len(told or []) or 1, "open production problem")] if live else []) + \
               (["how the latest changes did in production"] if recent_line else [])
        reply["systemMessage"] = f"Codela gave {AGENT} " + (", ".join(bits[:-1]) + " and " + bits[-1] if len(bits) > 1
                                                          else bits[0]) + " for this request."
    emit(reply)
    tell_codela([l.get("id") for l in pick if l.get("id")], "brief", sorted(set(fact_files)), told)


WEB_EXT = {"ts", "tsx", "js", "jsx", "mjs", "cjs", "vue", "svelte"}
C_EXT = {"c", "h", "cc", "cpp", "hpp", "m", "mm"}


def kind_of(path):
    """The kind of code a file is, by its ending: the website's languages are one kind, the C family another, every
    other language its own. "" for a folder or a file with no ending."""
    ext = os.path.splitext(str(path or ""))[1].lstrip(".").lower()
    return "web" if ext in WEB_EXT else "c" if ext in C_EXT else ext


def lesson_kinds(files):
    """{lesson id: the kinds of code its files are}; None for a lesson anchored to a folder or to no file (any kind)."""
    out = {}
    for rel, ls in (files or {}).items():
        if not isinstance(ls, list):
            continue
        kind = kind_of(rel) if rel != "*" and not rel.endswith("/") else ""
        for l in ls:
            if isinstance(l, dict) and l.get("id"):
                if not kind or out.get(l["id"], set()) is None:
                    out[l["id"]] = None
                else:
                    out.setdefault(l["id"], set()).add(kind)
    return out


def same_kind(lid, kinds, rels):
    """Is any of these files the kind of code the lesson is about? A lesson about the server's Python code has nothing
    to say about a web component: briefed for a request to rename a button, three backend lessons came back when the
    component was written and were asked about when it was finished (a review of the hook, Dec 18, 2026)."""
    mine = kinds.get(lid)
    return mine is None or bool(mine & {kind_of(r) for r in rels})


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
        if not os.path.exists(path):
            continue
        state = shown_state(path)
        # shown in full by a read or an edit in this copy of the repo
        done = set(state.get("recalled") or []) | set(shown_state(os.path.join(tempfile.gettempdir(), "codela-" + hashlib.sha1(
            f"{session}:{roots[0]}".encode()).hexdigest())).get("lessons") or [])
        order = [i for i in state.get("current") or [] if isinstance(i, str)]   # this request's briefing only
        kinds = lesson_kinds(anchors.get("files"))
        # only at a write of the kind of code the lesson is about; the others wait for one (never marked recalled)
        due = [i for i in order if i not in done and i not in shown_now and same_kind(i, kinds, wrote_code)]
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
        return "\n".join(["Codela: before you write this, remember from the start of this task (they may not all apply "
                          "to what you're writing: check your change against the ones that do; the lesson's file has "
                          "the details):"] +
                         [f"- [{l.get('severity', '')}] {short(l.get('summary', ''))} → {l.get('file', '')}"
                          for l in pick]), [l["id"] for l in pick]
    return "", []


def told_path(session):
    return os.path.join(tempfile.gettempdir(), "codela-told-" + hashlib.sha1(session.encode()).hexdigest())


def tally(ids=(), how="", facts=(), paused=()):
    """What Codela did for the person's current request, from what it actually showed (tell_codela's calls): lessons
    shown (briefed apart), files whose edit was paused, lessons put to the agent before it finished, files whose
    production numbers it saw. Never raises."""
    if not SESSION:
        return
    try:
        path = told_path(SESSION)
        st = read_state(path)
        add = lambda k, xs: st.__setitem__(k, sorted(set(st.get(k) or []) | {x for x in xs if isinstance(x, str) and x}))  # noqa: E731
        if how in ("read", "paused", "recall", "brief"):
            add("lessons", ids)
        if how == "brief":
            add("briefed", ids)
            add("briefed_facts", facts)
        if how == "check":
            add("checked", ids)
        add("facts", facts or ())
        add("paused", paused)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(st, f)
    except Exception:
        pass


def _n(k, word, plural=None):
    return f"{k} {word if k == 1 else (plural or word + 's')}"


def summary_line(session):
    """The line the person sees when Claude finishes a request: what Codela did on it, only what happened, nothing when
    nothing happened beyond the briefing (already said at the start). Clears the request's tally."""
    path = told_path(session)
    st = read_state(path)
    try:
        os.remove(path)
    except OSError:
        pass
    lessons, briefed = set(st.get("lessons") or []), set(st.get("briefed") or [])
    paused, checked = st.get("paused") or [], st.get("checked") or []
    facts, briefed_facts = set(st.get("facts") or []), set(st.get("briefed_facts") or [])
    if not (lessons - briefed or paused or checked or facts - briefed_facts):
        return ""
    parts = []
    if lessons:
        parts.append(f"{_n(len(lessons), 'production lesson')} shown to {AGENT}")
    if paused:
        parts.append(f"{_n(len(paused), 'edit')} paused for a check ({', '.join(paused[:3])}"
                     f"{'…' if len(paused) > 3 else ''})")
    if checked:
        parts.append(f"asked to check the change against {_n(len(checked), 'lesson')} before finishing")
    if facts:
        parts.append(f"production numbers for {_n(len(facts), 'file')}")
    return "Codela on this request: " + "; ".join(parts) + "."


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
    summarised the conversation to make room, the agent no longer has those lessons in front of it, so they count as
    listed, not seen: a change that matches one shows it in full again, and nothing else does (never a second pause for
    a file it already knows). The briefing may name them again too. `upto`: how much of the transcript was looked at."""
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
            state["listed"] = sorted(set(state.get("listed") or []) | set(state.get("lessons") or []))
            state["lessons"], state["recalled"] = [], []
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
    state.update(since=time.time(), written={}, related=[], asked_now=[], fixes=[], bases=bases)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    for root in roots:
        brief_path = os.path.join(tempfile.gettempdir(),
                                  "codela-brief-" + hashlib.sha1(f"{session}:{root}".encode()).hexdigest())
        brief_state = read_state(brief_path)
        if brief_state.get("current"):
            brief_state["current"] = []
            with open(brief_path, "w", encoding="utf-8") as f:
                json.dump(brief_state, f)


def note_done(session, root=None, written=(), related=()):
    """What this request did, for the check before it finishes (`finish`): when it started (`since`, new_request), the
    production code files it wrote in each copy of the repo (`written`), and the lessons about other files shown because
    code it wrote uses what they're about (`related`). Written only when something is new."""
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


def head_of(root):
    """The commit this copy of the repo is at, or "" (no git, no commit yet)."""
    try:
        r = subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=root, capture_output=True, text=True,
                           timeout=3)
    except Exception:
        return ""
    sha = r.stdout.strip() if r.returncode == 0 else ""
    return sha if re.fullmatch(r"[0-9a-f]{40,64}", sha) else ""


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


def main_base(root):
    """Where this branch left the repo's main branch (the remote's default, else origin/main or origin/master), or ""."""
    ref = _git_out(root, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD")
    for cand in ([ref] if ref else []) + ["origin/main", "origin/master"]:
        if _git_out(root, "rev-parse", "-q", "--verify", cand + "^{commit}"):
            sha = _git_out(root, "merge-base", "HEAD", cand)
            if re.fullmatch(r"[0-9a-f]{40,64}", sha):
                return sha
    return ""


def base_of(root, bases):
    """What this request's change is measured against: the commit the copy was at when the person asked (new_request),
    so work Claude committed during the request still counts, else the last commit. Cloud sessions are told to commit
    and push before they finish; against HEAD the engine check then saw nothing and the older rule asked instead (the
    owner's session, Dec 16, 2026)."""
    sha = (bases or {}).get(root) if isinstance(bases, dict) else None
    if not (isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40,64}", sha)):
        return "HEAD"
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


# A Codela fix task named in the person's request or opened by the agent: its file, its `Codela-fix:` line, the short
# "Codela task <id>" prompt the dashboard's links carry, or the helper's `--fix <id>`.
FIX_REF = re.compile(r"(?:\.codela/fixes/|Codela-fix:\s*`?|Codela task |--fix\s+)([0-9a-f]{8})\b")
# API list prices per million tokens (input, output, cache read, 5-minute cache write), as app/usage.py's PRICES;
# a 1-hour cache write is 2x input. Only for the person's line; Codela prices what's reported itself.
PRICES = {"opus": (4.0, 20.0, 0.20, 5.0), "sonnet": (2.0, 10.0, 0.10, 2.5), "haiku": (0.10, 0.50, 0.01, 0.125)}


def note_fix(session, text):
    """Remember, for this request, the fix tasks it works on (`fixes`, reset by new_request)."""
    ids = FIX_REF.findall(text or "")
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
    try:
        post_codela({"fix_usage": {"task": fixes[0], "since": round(float(state.get("since") or 0)),
                                   **{k: use[k] for k in ("input", "output", "cache_read", "cache_write",
                                                          "cache_write_1h", "model")}}})
    except Exception:
        pass
    return (f"Codela: this fix (task {fixes[0]}) used {_k(total)} tokens, about ${use['cost_usd']:.2f} at API prices. "
            "Codela keeps the total on its dashboard.")


def finish(data):
    """Stop: before the agent finishes, put to it once the check questions of the lessons it saw in this session that
    are about the production code it changed (or were in the task-start briefing), at most STOP_AT_ONCE, most severe
    first. Only briefed lessons are asked as they are; any other only when the change's code lines contain one of its
    specific code words (`change_code_text`, `strong_hits`), closest first: the file's most severe lessons never fill the three (shop-demo, Dec 17, 2026:
    a comment-only commit was asked about inventory batching). In eval round 36 (#417) the agent was briefed on "page calls: the median of the newest requests, never a
    mean; never the fire drill's page", reminded at its first code write, and still wrote a mean and listed the drill's
    page, twice: seeing a lesson isn't checking a change against it. The stop is blocked once with the questions; a
    Stop that comes from that (stop_hook_active) or a later one in the session finishes as asked."""
    global REPORT
    session = str(data.get("session_id") or "")
    if data.get("stop_hook_active"):
        return said(session, data, recheck(session, data))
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
        brief_ids |= set(briefed.get("current") or [])   # this request's briefing, not the session's
    # Codela's check said which lessons this change may repeat (none: finish as asked); this request's briefing goes
    # with it, so a briefed lesson is judged even when the new code has none of its words (eval round 36, #417)
    engine = engine_pick(roots, written, state.get("since"), set(state.get("asked_now") or []), sorted(brief_ids),
                         state.get("bases"))
    if engine is not None:
        pick, report, digest = engine
        if not pick:
            return said(session, data)
        state["verify"] = {"ids": [l["id"] for l in pick], "hash": digest,
                           "stories": {l["id"]: l["story"] for l in pick if l.get("story")}}
        return ask_checks(path, state, asked, pick, report, ENGINE_HEAD, timeline(pick))
    if not (seen | brief_ids) - asked:
        return said(session, data)         # nothing (new) was shown in this session: nothing to ask, no git to run
    for root in roots:
        anchors = read_state(os.path.join(root, ".codela", "anchors.json"))
        files = anchors.get("files") if isinstance(anchors.get("files"), dict) else {}
        if not any(isinstance(l, dict) and l.get("check") for ls in files.values() if isinstance(ls, list) for l in ls):
            continue                 # no lesson here has a check question yet
        changed = {r for r in confirm_writes(root, written.get(root), state.get("bases"))
                   + git_changed(root, state.get("since"), state.get("bases"))
                   if isinstance(r, str) and CODE_EXT.search(r) and not NOT_CODE.search(r)}
        if not changed:
            continue
        code = None  # the change's code lines, read once and only when a lesson that wasn't briefed needs them
        count, own, grep = {}, set(), {}   # for strong_hits: how many lessons hold each code word, the changed files' names
        kinds = lesson_kinds(files)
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
            if lid in brief_ids and not same_kind(lid, kinds, changed):
                continue             # briefed, but the request changed another kind of code than the lesson's
            if lid not in brief_ids:     # the person asked about a briefed one; any other must match the change
                if not (lid in seen and (hit or lid in related)):
                    continue
                if code is None:
                    code = change_code_text(root, changed, state.get("bases"))
                    in_lessons = {}
                    for ls2 in files.values():
                        for l2 in ls2 if isinstance(ls2, list) else []:
                            for k in set(l2.get("keys") or []) if isinstance(l2, dict) else ():
                                in_lessons.setdefault(k, set()).add(l2.get("id"))
                    count = {k: len(v) for k, v in in_lessons.items()}
                    own = {os.path.splitext(os.path.basename(r.rstrip("/")))[0] for r in changed}
                # Only a specific code word ties a lesson to the change (the pause's rule, `strong_hits`): any code
                # word did until Dec 18, 2026, and one that is all over the lesson's own file (`gRPC`, `getState`,
                # `change_type` on the OpenTelemetry Collector) asked about changes that had nothing to do with it.
                hits = strong_hits(l, code, root, count, own, grep)
                if not hits:
                    continue         # about this file, not about what changed in it: never asked to fill the three
                near = (-len(hits), -score(l, code))
            else:
                near = (-1, 0)       # briefed for this request: as near as one specific word
            found[lid] = (near, order.get(l.get("severity"), 4), len(found), l)
            if not report and isinstance(anchors.get("report"), str):
                report = anchors["report"]
    if not found:
        return said(session, data)
    # closest to the change first, then most severe: by severity alone, a file's three most severe matches took the
    # three questions and the lesson the change really repeated went unasked
    pick = [l for *_, l in sorted(found.values(), key=lambda x: x[:3])][:STOP_AT_ONCE]
    # once each, also those past the cap: the agent finishes next time
    return ask_checks(path, state, asked | set(found), pick, report, CHECK_HEAD)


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


def changed_lines(diff):
    """The lines a git diff adds or removes (inside its hunks: never the ---/+++ file headers)."""
    out, in_hunk = [], False
    for ln in diff.splitlines():
        if ln.startswith("diff --git"):
            in_hunk = False
        elif ln.startswith("@@"):
            in_hunk = True
        elif in_hunk and ln[:1] in "+-":
            out.append(ln[1:])
    return out


def change_code_text(root, changed, bases=None, limit=200000):
    """This request's change to the files `changed`, its code lines only (`code_lines`): the lines added or removed
    against the request's start (`base_of`) and new untracked files whole. Without git, the files' whole text."""
    files = sorted(changed)[:FINISH_MAX_FILES]
    lines, whole = [], files
    try:
        r = subprocess.run(["git", "diff", base_of(root, bases), "--", *files], cwd=root, capture_output=True,
                           text=True, timeout=5)
        if r.returncode == 0:
            lines = changed_lines(r.stdout)
            r = subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "--", *files], cwd=root,
                               capture_output=True, text=True, timeout=5)
            whole = [x.strip() for x in r.stdout.splitlines() if x.strip()] if r.returncode == 0 else []
    except Exception:
        pass
    for rel in whole:
        try:
            with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as f:
                lines += f.read(limit).splitlines()
        except OSError:
            continue
    return "\n".join(code_lines(lines))[:limit]


CHECK_HEAD = ("Codela: before you finish, check your change against these lessons from this repo's production history. "
              "Answer each from your diff; if any answer is no, fix it first (one that isn't about your change: say so "
              "in a line and finish):")
ENGINE_HEAD = ("Codela: before you finish, check your change against these lessons from this repo's production history: "
            "Codela's check of your change says it may repeat them. Answer each from your diff; if any answer is no, fix "
            "it first (one that isn't about your change: say so in a line and finish):")
# Codex and Antigravity show the person nothing of Codela's own, so there the agent is asked to say it. Only with the
# questions, so the line stands for a check that was really asked for.
TELL = ('If any of them was about your change, end your reply with one short line for the person, starting with "Codela:": '
        "that you checked this change against {n} from this repo, and what you found or fixed. Say only what you did. If "
        "none was about it, leave that line out.")
FINISH_API = "https://api.usecodela.com/api/agent/finish-check"
FINISH_TIMEOUT = 10        # Codela answers in about a second; the person is waiting for Claude to finish
FINISH_WAIT = 30           # ...unless its screen flagged something: then it confirms it first, and the hook asks again
FINISH_POLL = 1.5          # seconds between asks
FINISH_MAX_CHARS = 300000  # the change sent; Codela keeps the production files that fit its 60,000-character view
FINISH_MAX_FILES = 50


def ask_checks(path, state, asked, pick, report, head, notice=""):
    """Block the stop once with the picked lessons' check questions, and remember them as asked (in the session, and in
    this request: `asked_now`, which the engine check goes by). `notice`: what the person sees (Claude Code only)."""
    global REPORT
    ids = {l["id"] for l in pick}
    state["asked"] = sorted(set(asked) | set(state.get("asked") or []) | ids)
    state["asked_now"] = sorted(set(state.get("asked_now") or []) | ids)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    lines = [head] + [f"{i}. {' '.join(l['check'].split())[:300]} → {l.get('file', '')}" for i, l in enumerate(pick, 1)]
    if not CLAUDE:
        lines.append(TELL.format(n=_n(len(pick), "production lesson")))
    out = {"decision": "block", "reason": "\n".join(lines)}
    if notice and CLAUDE:
        out["systemMessage"] = notice
    emit(out)
    REPORT = report
    tell_codela([l["id"] for l in pick], "check")


def change_diff(root, changed, bases=None):
    """This request's change to the production code files `changed`, as a git diff: against the commit the request
    started from (`base_of`, so what Claude committed meanwhile is in it), and new untracked files in full. "" without
    git."""
    files = sorted(changed)[:FINISH_MAX_FILES]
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


def post_verify(report, diff, ids, changed):
    """Codela's re-check of the lessons it asked about, on the change as it is now."""
    return post_finish(report, diff, body={"diff": diff, "only": list(ids)[:STOP_AT_ONCE], "changed": bool(changed),
                                           "wait": True})


def post_finish(report, diff, briefed=(), body=None, asked=()):
    """Codela's answer to "which lessons may this change repeat?" (the repo's report token, no redirects followed)."""
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):   # the change goes to api.usecodela.com and nowhere else
        def redirect_request(self, *a, **k):
            return None
    # "wait": this hook can ask again, so Codela may take the time to confirm what its quick screen flagged
    # "asked": what this request was already asked, so Codela neither judges it again nor counts it as a new question
    body = body or {"diff": diff, "briefed": list(briefed)[:10], "wait": True, "asked": sorted(asked)[:50]}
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


def finish_answer(report, diff, briefed, post=None, done="lessons", asked=()):
    """Codela's lessons to ask for this change. Its quick screen answers at once when it flags nothing; when it flags
    something, Codela confirms it against the change first (several seconds) and this asks again until it has, for at
    most FINISH_WAIT seconds in all. `post` / `done`: the same for the re-check after the agent answered (its answer
    has "outcome")."""
    start = time.time()
    answer = within(post or (lambda: post_finish(report, diff, briefed, asked=asked)), FINISH_TIMEOUT + 1)
    ticket = answer.get("pending") if isinstance(answer, dict) else None
    while isinstance(ticket, str) and ticket and time.time() - start < FINISH_WAIT:
        time.sleep(FINISH_POLL)
        got = within(lambda: finish_result(report, ticket), 6)
        if isinstance(got, dict) and done in got:
            return got
    return answer


def engine_change(roots, written, since, empty=False, bases=None):
    """(report token, diff) of this request's change to production code, in the first copy of the repo whose
    anchors.json turns Codela's check on (`finish_check`: "engine"); None when none does or nothing changed (`empty`:
    (report token, "") then, for the re-check: an agent that undid its risky edit leaves no change behind)."""
    first = None
    for root in roots:
        anchors = read_state(os.path.join(root, ".codela", "anchors.json"))
        report = anchors.get("report") if isinstance(anchors.get("report"), str) else ""
        if anchors.get("finish_check") != "engine" or not report:
            continue
        changed = {r for r in confirm_writes(root, written.get(root), bases) + git_changed(root, since, bases)
                   if isinstance(r, str) and CODE_EXT.search(r) and not NOT_CODE.search(r)}
        diff = change_diff(root, changed, bases) if changed else ""
        if diff.strip():
            return report, diff
        first = first or (report, "")
    return first if empty else None


def engine_pick(roots, written, since, asked, briefed=(), bases=None):
    """(lessons to ask [{id, check, file, story}], report token, the change's hash) from Codela's check of this
    request's change (app/finish_check.py); None when no repo turns it on, nothing changed, or the check couldn't answer
    (the hook's own rule then decides, as before). Only then does code leave the machine."""
    change = engine_change(roots, written, since, bases=bases)
    if not change:
        return None
    report, diff = change
    answer = finish_answer(report, diff, briefed, asked=asked)
    if not isinstance(answer, dict) or not isinstance(answer.get("lessons"), list):
        return None
    pick = []
    for l in answer["lessons"]:
        if (isinstance(l, dict) and isinstance(l.get("id"), str) and isinstance(l.get("check"), str)
                and l["check"].strip() and l["id"] not in asked and len(pick) < STOP_AT_ONCE):
            pick.append({"id": l["id"], "check": l["check"], "file": str(l.get("file") or ""),
                         "story": " ".join(str(l.get("story") or "").split())[:200],
                         "rule": " ".join(str(l.get("rule") or "").split())[:200]})
    return pick, report, hashlib.sha1(diff.encode()).hexdigest()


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
    written = state.get("written") if isinstance(state.get("written"), dict) else {}
    roots = list(dict.fromkeys([repo_root(data)] + [r for r in written if isinstance(r, str)]))
    change = engine_change(roots, written, state.get("since"), empty=True, bases=state.get("bases"))
    if not change:
        return ""
    report, diff = change
    changed = hashlib.sha1(diff.encode()).hexdigest() != pending.get("hash")
    answer = finish_answer(report, diff, (), post=lambda: post_verify(report, diff, ids, changed), done="outcome")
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
        if str(data.get("prompt") or "").lstrip().startswith((CHECK_HEAD, ENGINE_HEAD)):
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
            note_fix(SESSION, str(data.get("prompt") or ""))   # a fix task the request names (the dashboard's links)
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
    command = str(command)
    try:   # the agent opening a Codela fix task (its file, or the helper's --fix)
        note_fix(SESSION, " ".join([str(args.get("file_path") or ""), command]))
    except Exception:
        pass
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
    related = elsewhere(files, text, written, root) if written and not rels else []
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
    state = shown_state(state_path)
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
        # A write shows only the lessons its change matches, paused or not: the rest of the three used to be filled
        # with the file's most severe lessons, so one real match brought two that had nothing to do with the change
        # (changing NO_SUCCESS_GRACE_MIN paused with a lesson about auto-linking repos and one about GitHub
        # membership). They are still counted in the "N more" line.
        pick = [l for l in pick if score(l, text) > 0 or l.get("id") in strong]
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
    # Tied to the new code only by sharing a folder and an ordinary word: background, one line each. Listed, not
    # seen, and never "related", so the check before finishing doesn't ask about them (Polar, Dec 19, 2026: 17 such
    # lessons, 3 relevant, yet the only tie to the real repeats found at new files).
    nearby = [l for l in related if l.get("nearby")]
    seen.update(l.get("id") for l in pick + [l for l in related if not l.get("nearby")])
    seen_facts.update(new_facts)
    listed_before.update(l.get("id") for l in listed + nearby)
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump({"files": sorted(seen_files), "lessons": sorted(i for i in seen if i),
                   "listed": sorted(i for i in listed_before if i), "facts": sorted(seen_facts),
                   "noted": sorted(noted), "spread": spread_cache, "upto": state.get("upto")}, f)
    if related:   # lessons about other files, shown because the code written uses what they're about
        try:
            note_done(session, related=[l.get("id") for l in related if l.get("id") and not l.get("nearby")])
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
        tally(paused=rels)
        if CLAUDE:
            out["systemMessage"] = (f"Codela paused {AGENT}'s edit to {', '.join(rels[:3])} once, so it checks the change "
                                    f"against {_n(len(pick), 'lesson')} from this repo's production history first.")
    else:
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text_out}}
    emit(out)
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
    emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}})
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


def elsewhere(files, text, written, root=None, cache=None):
    """Lessons about other files that the new code is tied to: it holds one of the lesson's specific code words
    (`strong_hits`: long, code-shaped, in few lessons and few code files), or it uses any of its code words in a file
    in the same folder as one of the lesson's own files. Closest first (most specific words, then most words), then the
    most severe. Only for production code: tests, docs and the agents' own files get none (NOT_CODE).
    Any code word used to be enough: on SigNoz (Dec 18, 2026, the hook replayed on 120 real pull requests) new files
    got 244 lessons on 73 changes, tied by words every Go or TypeScript file has (`required`, `omitempty`, `String`,
    `onClick`), and two blind reviewers found 4 of a sampled 30 relevant."""
    if not text or not any(not NOT_CODE.search(r) for r in written):
        return []
    order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    cache = {} if cache is None else cache
    lessons, at, holders = {}, {}, {}
    for path, ls in files.items():
        if path == "*":
            continue                  # the team's code-word rules: already matched against every change (`wide`)
        for l in ls:
            if not isinstance(l, dict):
                continue
            i = l.get("id")
            at.setdefault(i, []).append(path)
            if i not in lessons:
                lessons[i] = l
                for k in set(l.get("keys") or []):
                    holders.setdefault(k, set()).add(i)
    count = {k: len(v) for k, v in holders.items()}
    own = {os.path.splitext(os.path.basename(r.rstrip("/")))[0] for r in written}
    folders = {os.path.dirname(r.rstrip("/")) for r in written if not NOT_CODE.search(r)}
    found, hits_of = [], {}
    for n_seen, (i, l) in enumerate(lessons.items()):
        n = score(l, text)
        if not n:
            continue
        hits = strong_hits(l, text, root, count, own, cache) if root else [k for k in l.get("keys") or []]
        near = any(os.path.dirname(p.rstrip("/")) in folders for p in at[i])
        if hits or near:
            hits_of[i] = hits
            found.append(((-len(hits), -n, order.get(l.get("severity"), 4), n_seen), i, l))
    out = []
    for _, i, l in sorted(found, key=lambda x: x[0]):
        words = [str(k).strip("/").split(".")[0] for k in l.get("keys") or [] if str(k).strip("/") in text]
        about = next((p for p in at[i] if any(w and w in p for w in words)), at[i][0])   # the file it names, if any
        out.append(dict(l, about=about, nearby=not hits_of[i]))
    return out


def related_text(related, written):
    """Lessons about other files for new code: the ones the code is tied to by a specific code word in full, to check
    against; the ones tied only by the lesson's folder and an ordinary word after them, one line each, as background."""
    where = "this file" if len(written) == 1 else "these files"
    close = [l for l in related if not l.get("nearby")]
    nearby = [l for l in related if l.get("nearby")]
    out = []
    if close:
        if any(l.get("imported") for l in close):
            out.append(f"Codela: no lesson is about {where} yet, but your change uses code that your team's rules and "
                       "Codela's lessons about other files in this repo are about. Check it against them, and open the "
                       "file each one points to for the details:")
        else:
            out.append(f"Codela: no lesson is about {where} yet, but your change uses code that these production "
                       "lessons about other files in this repo are about. Check it against them, and open a lesson's "
                       "file for the evidence and ways to fix it:")
        out += [f"- [{l.get('severity', '')}] {l.get('summary', '')} → {l.get('file', '')} (about {l.get('about', '')})"
                for l in close]
    if nearby:
        out.append(("Codela, for background" if not close else "For background") + f": {_n(len(nearby), 'lesson')} "
                   f"about other files in this folder name{'s' if len(nearby) == 1 else ''} something your change "
                   "also uses. " + ("It" if len(nearby) == 1 else "They") + " may not apply here; open one only if "
                   "your change does what it describes:")
        out += [f"- {short(l.get('summary', ''))} → {l.get('file', '')} (about {l.get('about', '')})" for l in nearby]
    return "\n".join(out)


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
    tally(ids or (), how, facts or ())
    if not (ids or facts or problems):
        return
    post_codela({"lesson_ids": ids, "how": how, **({"facts": list(facts)[:5]} if facts else {}),
                 **({"problems": list(problems)[:5]} if problems else {})})


def post_codela(body):
    """POST a report to Codela's agent-events: with the Codela key if one is set, the repo's report token otherwise."""
    key = os.environ.get("CODELA_KEY", "")
    if not (key or REPORT or os.environ.get("CLAUDE_CODE_REMOTE")):
        return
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


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
