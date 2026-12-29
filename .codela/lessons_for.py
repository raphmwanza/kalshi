#!/usr/bin/env python3
"""Codela: what this repo learned in production about the files you're about to change.

    python3 .codela/lessons_for.py app/payments.py web/src/cart.ts
    python3 .codela/lessons_for.py --diff
    python3 .codela/lessons_for.py --fix <task id>
    python3 .codela/lessons_for.py --start <task id>

Prints the lessons about those files and how that code behaves in production (requests, speed, errors, database
calls), both from .codela/anchors.json, which Codela keeps up to date: no key, no sign-in, no network. Codela records
production numbers for the files behind busy, slow or failing pages.

For agents that can't run Codela's before-edit hook or its MCP tool (Codex cloud, other agents): run it before you
change a file. A Codela key made earlier still works (CODELA_KEY, or a Claude Code cloud session's network secret): then
files without recorded numbers are also looked up live, and the key goes to api.usecodela.com and nowhere else. New keys
aren't made any more: for live numbers, sign in to Codela's production_facts tool from Claude Code, Cursor or Codex on
your computer (https://usecodela.com/docs/agent-tools).

`--diff`, before you finish (also after you commit): the lessons about the code files you changed (git: changed since
this branch left the repo's main branch, committed or not, and new untracked files; without a main branch to compare
with, against the last commit), and what to check. Codela reads the change itself with the code around it, as it does for
agents with its hooks (.codela/before_edit.py: the change goes to api.usecodela.com with the repo's report token, isn't
kept, and nothing is sent once your team takes that check out of .claude/settings.json), and asks only about a mistake it
finds. When it can't be reached: the check questions of the lessons whose code words are in the lines you added or
removed, to answer from your diff; fix what's a no.

`--fix <id>` prints one open production problem's task (a fix task, or one to look into), as Codela has it now, with the
repo's report token from anchors.json (it reads that repo's open problems only; no key); without Codela, the copy in
.codela/fixes/<id>.md. Codela's reminder names the id when it tells the agent about a problem this copy doesn't have yet.

`--start <id>`, before you fix one: tells your teammates' agents that this one is being fixed, and tells you when somebody
already started or its fix is already merged (`--anyway` when your person says to go on all the same). It sends the task's
id and a hash that tells this copy of the repo from another; never a name.
Standard library only. Managed by Codela (usecodela.com): edits here are replaced on the next update.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time

API = "https://api.usecodela.com/mcp"
PROBLEMS_API = "https://api.usecodela.com/api/agent/open-problems"
START_API = "https://api.usecodela.com/api/agent/fix-start"
TIMEOUT = 20
DOCS = "https://usecodela.com/docs/agent-tools"   # signing in to the production_facts tool from a local agent
# Where live numbers come from now: new keys aren't made any more (Dec 2026), so never send an agent to set one up.
LIVE = ("For live numbers on any file, sign in to Codela's production_facts tool from Claude Code, Cursor or Codex on "
        f"your computer ({DOCS}); cloud sessions can't sign in.")
# Production code, for --diff: not tests, docs, or the agents' and Codela's own files (as in before_edit.py).
CODE_EXT = re.compile(r"\.(?:py|pyi|ipynb|ts|tsx|js|jsx|mjs|cjs|vue|svelte|go|rb|java|kt|kts|scala|rs|php|cs|swift|c|h|cc|"
                      r"cpp|hpp|m|mm|ex|exs|erl|clj|dart|lua|sql)$", re.I)
NOT_CODE = re.compile(r"(?:^|/)(?:\.codela|\.claude|\.codex|\.gemini|\.opencode|\.agents|\.cursor|\.github|docs?|tests?|__tests__|spec|evals?|examples?)/"
                      r"|(?:^|/)test_[^/]*$|_test\.[a-z]+$|\.(?:test|spec)\.[a-z]+$|\.(?:md|mdx|rst)$", re.I)


def repo_root():
    d = os.path.abspath(os.getcwd())
    while True:
        if os.path.exists(os.path.join(d, ".codela", "anchors.json")):
            return d
        up = os.path.dirname(d)
        if up == d:
            return os.path.abspath(os.getcwd())
        d = up


def relative(path, root):
    rel = os.path.relpath(os.path.abspath(path), root).replace(os.sep, "/")
    return None if rel.startswith("../") else rel


def repo_name(root):
    """owner/name from the git remote, so Codela knows which repo's production to read."""
    try:
        url = subprocess.run(["git", "-C", root, "remote", "get-url", "origin"], capture_output=True, text=True,
                             timeout=5).stdout.strip()
    except Exception:
        return ""
    m = re.search(r"github\.com[:/]+([\w.-]+/[\w.-]+?)(?:\.git)?/?$", url)
    return m.group(1).lower() if m else ""


def lessons_text(rels, files):
    out, seen = [], set()
    for rel in rels:
        mine = [l for l in files.get(rel) or [] if l.get("id") not in seen]
        if not mine:
            continue
        out.append(f"Lessons about {rel}:")
        for l in mine:
            seen.add(l.get("id"))
            out.append(f"- [{l.get('severity', '')}] {l.get('summary', '')} → {l.get('file', '')}")
            places = [p for p in (l.get("elsewhere") or []) if isinstance(p, str) and p][:6]
            if places:   # Codela's look-alike search (private repos only): tell the person, ask before fixing
                out.append("  Codela also found the same mistake in existing code: " +
                           ", ".join(f"`{p}`" for p in places) + ". Don't change those unasked: when you're done, "
                           "tell the person and ask whether to fix them too.")
    if not out:
        return "Codela has no lessons about these files. The rules in .codela/lessons.md still apply.", []
    out.insert(0, "Codela: this repo learned these lessons in production. Follow them in your change, and open a "
                  "lesson's file for the evidence and ways to fix it.")
    return "\n".join(out), sorted(i for i in seen if i)


def key_header():
    key = os.environ.get("CODELA_KEY", "").strip()
    if key:
        return {"X-Codela-Key": key}
    if os.environ.get("CLAUDE_CODE_REMOTE"):
        return {}   # Claude Code cloud: the environment's network secret adds the key
    return None


def post(body, headers):
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):   # the key goes to api.usecodela.com and nowhere else
        def redirect_request(self, *a, **k):
            return None
    req = urllib.request.Request(API, data=json.dumps(body).encode(), method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "codela-lessons-for/1",
        **headers})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode() or "{}")


def facts_text(rels, repo, headers):
    args = {"files": rels}
    if repo:
        args["repo"] = repo
    try:
        reply = post({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "production_facts", "arguments": args}}, headers)
    except Exception as e:
        code = getattr(e, "code", None)
        if not headers and code in (None, 401, 403):   # a cloud session without a key made earlier: nothing to set up
            return f"Live production numbers: not available, this session has no Codela key. {LIVE}"
        why = ("the key was refused (check CODELA_KEY)" if code in (401, 403)
               else "api.usecodela.com isn't reachable from here (allow it in the environment's internet access)"
               if code is None else f"Codela answered {code}")
        return f"Live production numbers: not available, {why}."
    result = reply.get("result") or {}
    text = "\n".join(c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text").strip()
    if reply.get("error") or not text:
        return "Production numbers: not available right now."
    return text


def tell_codela(ids, headers, how="read"):
    """Count the lessons shown on the dashboard (lesson ids only), like the before-edit hook does."""
    if not ids or headers is None:
        return
    try:
        import urllib.request
        req = urllib.request.Request(API.replace("/mcp", "/api/agent-events"), method="POST",
                                     data=json.dumps({"lesson_ids": ids[:5], "how": how}).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": "codela-lessons-for/1",
                                              **headers})

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        urllib.request.build_opener(NoRedirect).open(req, timeout=5).close()
    except Exception:
        pass


def fix_task(task_id, root):
    """One open production problem's task: from Codela (the repo's report token), else this copy's .codela/fixes/ file."""
    if not re.fullmatch(r"[0-9a-f]{8}", task_id or ""):
        return "Codela: a task id is 8 letters and digits, e.g. `python3 .codela/lessons_for.py --fix 1a2b3c4d`."
    try:
        with open(os.path.join(root, ".codela", "anchors.json"), encoding="utf-8") as f:
            token = json.load(f).get("report") or ""
    except Exception:
        token = ""
    why = ""
    if isinstance(token, str) and token.startswith("cdc_"):
        import urllib.request

        class NoRedirect(urllib.request.HTTPRedirectHandler):   # the token goes to api.usecodela.com and nowhere else
            def redirect_request(self, *a, **k):
                return None
        req = urllib.request.Request(f"{PROBLEMS_API}?id={task_id}", headers={
            "X-Codela-Report": token, "Accept": "application/json", "User-Agent": "codela-lessons-for/1"})
        try:
            with urllib.request.build_opener(NoRedirect).open(req, timeout=TIMEOUT) as r:
                problem = json.loads(r.read().decode() or "{}").get("problem") or {}
            if isinstance(problem.get("text"), str) and problem["text"].strip():
                return problem["text"].strip()
        except Exception as e:
            code = getattr(e, "code", None)
            why = ("Codela says it isn't open any more (fixed, or production recovered)" if code == 404
                   else "api.usecodela.com isn't reachable from here" if code is None else f"Codela answered {code}")
    local = os.path.join(root, ".codela", "fixes", f"{task_id}.md")
    if os.path.exists(local):
        with open(local, encoding="utf-8") as f:
            text = f.read()
        if text.startswith("<!--") and "\n\n" in text:
            text = text.split("\n\n", 1)[1]
        return text.strip() + ("\n\n(From this copy of the repo: " + why + ".)" if why else "")
    return f"Codela: no task {task_id} here" + (f" ({why})." if why else ".")


def copy_id(root):
    """Tells this copy of the repo from a teammate's, and nothing else about it: a hash. The agent Codela's Autopilot started runs in GitHub Actions."""
    import hashlib
    import socket
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return "autopilot"
    return hashlib.sha1("|".join([socket.gethostname(), os.path.realpath(root), _git(root, "config", "user.email")]).encode()).hexdigest()[:16]


def ago(minutes):
    return ("just now" if minutes < 2 else f"{minutes} minutes ago" if minutes < 90 else f"{round(minutes / 60)} hours ago" if minutes < 2880
            else f"{round(minutes / 1440)} days ago")


def start_fix(task_id, root, anyway=False):
    """About to fix one of Codela's tasks: is somebody on it already? If not, the team's other agents are told that this one is."""
    if not re.fullmatch(r"[0-9a-f]{8}", task_id or ""):
        return "Codela: a task id is 8 letters and digits, e.g. `python3 .codela/lessons_for.py --start 1a2b3c4d`."
    line = f"`Codela-fix: {task_id}`"
    try:
        with open(os.path.join(root, ".codela", "anchors.json"), encoding="utf-8") as f:
            token = json.load(f).get("report") or ""
        import urllib.request

        class NoRedirect(urllib.request.HTTPRedirectHandler):   # the token goes to api.usecodela.com and nowhere else
            def redirect_request(self, *a, **k):
                return None
        req = urllib.request.Request(START_API, data=json.dumps({"id": task_id, "who": copy_id(root), "anyway": anyway}).encode(), headers={
            "X-Codela-Report": token, "Content-Type": "application/json", "User-Agent": "codela-lessons-for/1"})
        with urllib.request.build_opener(NoRedirect).open(req, timeout=TIMEOUT) as r:
            got = json.loads(r.read().decode() or "{}")
    except Exception as e:
        if getattr(e, "code", None) == 404:
            return (f"Codela: task {task_id} isn't open any more (fixed, or production recovered). Don't start on it: tell the person you're working with.")
        return f"Codela couldn't be reached, so your teammates' agents don't know. Go on, and put {line} in the pull request."
    if got.get("yours") is True:
        return (f"Codela: this one is yours. Your teammates' agents hear that it's being fixed. Put {line} in the pull request: that keeps it yours "
                "(without a pull request, for 2 hours).")
    if got.get("merged") is not None:
        return (f"Codela: a fix for this was already merged{' (#%s)' % got['merged'] if got['merged'] else ''}, and Codela is checking production. "
                "Don't fix it again: tell the person you're working with.")
    if got.get("yours") is not False:
        return f"Codela gave no clear answer. Go on, and put {line} in the pull request."
    pr = f": pull request #{int(got['pr'])}" if got.get("pr") else ""
    return (f"Codela: somebody else on the team started on this {ago(int(got.get('minutes') or 0))}{pr}. Don't start a second fix. Tell the person "
            f"you're working with, and ask whether to go on anyway; only if they say so: `python3 .codela/lessons_for.py --start {task_id} --anyway`.")


def _git(root, *args):
    try:
        r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=10)
    except Exception:
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def base_of(root):
    """What "your change" is measured against: where this branch left the repo's main branch (the remote's default
    branch, else origin/main or origin/master), so work already committed counts too, else the last commit. Cloud agents
    (Codex in the cloud) commit before they finish, and against the last commit the check then saw no change at all."""
    ref = _git(root, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD")
    for cand in ([ref] if ref else []) + ["origin/main", "origin/master"]:
        if _git(root, "rev-parse", "-q", "--verify", cand + "^{commit}"):
            sha = _git(root, "merge-base", "HEAD", cand)
            if re.fullmatch(r"[0-9a-f]{40,64}", sha):
                return sha
    return "HEAD"


def changed_code(root):
    """The code files changed in this copy of the repo: since the branch left the main branch (`base_of`; committed or
    not, staged or not) and new untracked ones."""
    out = []
    for args in (["diff", "--name-only", "--relative", base_of(root)], ["ls-files", "--others", "--exclude-standard"]):
        try:
            r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=10)
        except Exception:
            continue
        if r.returncode == 0:
            out += [x.strip() for x in r.stdout.splitlines()[:2000] if x.strip()]
    return [r for i, r in enumerate(out) if r not in out[:i] and CODE_EXT.search(r) and not NOT_CODE.search(r)
            and os.path.exists(os.path.join(root, r))]


ASK_AT_ONCE = 3      # check questions --diff asks, like the hook's finish check: a wall of them gets skimmed
# Only lessons whose code words the change's code lines contain are asked, never topped up with the file's most severe:
# on shop-demo (Dec 17, 2026) a commit that only added a comment to shop/routes.py got three questions about inventory
# batching, and questions about code the change never touched teach agents to skip the check.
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
    """The lines a git diff adds or removes (inside its hunks: never the ---/+++ file headers, so a removed SQL
    comment or an added `++i;` isn't taken for one)."""
    out, in_hunk = [], False
    for ln in diff.splitlines():
        if ln.startswith("diff --git"):
            in_hunk = False
        elif ln.startswith("@@"):
            in_hunk = True
        elif in_hunk and ln[:1] in "+-":
            out.append(ln[1:])
    return out


def change_text(root, rels, limit=200_000):
    """The code lines this change added or removed in those files (whole text for a new, untracked file), comments and
    blank lines left out (`code_lines`): a comment saying "checkout" isn't a change to checkout."""
    base, out = base_of(root), []
    for rel in rels:
        d = _git(root, "diff", "--relative", base, "--", rel)
        if d:
            out += changed_lines(d)
        else:
            try:
                with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as f:
                    out += f.read(limit).splitlines()
            except Exception:
                pass
    return "\n".join(code_lines(out))[:limit]


def score(lesson, text):
    """How many of a lesson's code words the change contains (whole words for identifiers, whole segments for routes):
    the before-edit hook's own matching."""
    n = 0
    for k in lesson.get("keys") or []:
        if not isinstance(k, str) or not k or k.strip("/") not in text:
            continue
        if "/" in k:
            core = re.escape(k.strip("/"))
            n += re.search(r"(?:(?<=/)|(?<![A-Za-z0-9_./-]))" + core + r"(?![A-Za-z0-9_/-])", text) is not None
        elif "." in k or "-" in k:
            n += re.search(r"(?<![A-Za-z0-9_.-])" + re.escape(k) + r"(?![A-Za-z0-9_-])", text) is not None
        else:
            n += re.search(r"(?<![A-Za-z0-9_])" + re.escape(k) + r"(?![A-Za-z0-9_])", text) is not None
    return n


CAREFUL_WAIT = 90      # seconds: it opens the repo, so an answer takes up to a minute or so
IN_CLAUDE = ("Codela reads this change itself before you push it or finish (when api.usecodela.com can be reached from here), and stops "
             "you if it makes a mistake this repo already learned from, so there's no question to answer here.")


def hook_script(root):
    """(Codela's before-edit script as a module, the repo's report token): .codela/before_edit.py knows how to have a change read. None when
    this repo's check is off, or the team took it out of the agent settings, which also means its changes aren't to be sent."""
    try:
        with open(os.path.join(root, ".codela", "anchors.json"), encoding="utf-8") as f:
            anchors = json.load(f)
        report = anchors.get("report")
        if anchors.get("finish_check") != "engine" or not isinstance(report, str) or not report:
            return None
        spec = importlib.util.spec_from_file_location("codela_before_edit", os.path.join(root, ".codela", "before_edit.py"))
        mod = importlib.util.module_from_spec(spec)
        write, sys.dont_write_bytecode = sys.dont_write_bytecode, True      # no __pycache__ left in the team's repo
        try:
            spec.loader.exec_module(mod)
        finally:
            sys.dont_write_bytecode = write
        mod.AGENT, mod.CLAUDE, mod.PLUGIN = "Claude", True, ""      # .claude/settings.json is where a team says no
        return (mod, report) if mod.finish_entry(root) else None
    except Exception:
        return None


def careful(root, rels, hook, report):
    """Codela's own reading of this change, by the check agents with hooks get: the lessons whose mistake it makes ([] = none), "later"
    while it's still reading, None when it can't say (off for this repo, no network, the plan's month used up).

    Why (Dec 27, 2026): the word list's questions were about the change 5 times in 16 on Codela's own changes, 1 in 4 the day this was
    written, and never found a mistake; this reading was right 95 times in 97 (evals/ninety)."""
    try:
        diff = hook.change_diff(root, rels, {root: base_of(root), hook.BRANCH_KEY + root: hook.branch_of(root)})
        if not diff.strip():
            return None
        kept = os.path.join(tempfile.gettempdir(), f"codela-diff-{hook.digest_of(diff)[:16]}.json")      # this change's answer, still being read last time
        ticket = hook.read_state(kept).get("ticket")
        hook.FINISH_WAIT, hook.DEADLINE = CAREFUL_WAIT, time.time() + CAREFUL_WAIT + 5
        ask = (lambda: {"pending": ticket}) if ticket else (lambda: hook.post_finish(report, diff, copy=hook.this_copy(root, diff)))
        got = hook.finish_answer(report, diff, post=ask)
        if os.path.exists(kept):
            os.remove(kept)
        if isinstance(got, dict) and isinstance(got.get("pending"), str):
            if ticket:      # asked twice: that answer is gone (Codela restarted)
                return None
            with open(kept, "w", encoding="utf-8") as f:
                json.dump({"ticket": got["pending"]}, f)
            return "later"
        if not isinstance(got, dict) or not isinstance(got.get("lessons"), list) or got.get("read") is False:
            return None
        return [l for l in got["lessons"] if isinstance(l, dict) and isinstance(l.get("check"), str) and l["check"].strip()][:ASK_AT_ONCE]
    except Exception:
        return None


def diff_check(root, files):
    """--diff: (text, lesson ids, ids whose check question was printed) for the code files changed here."""
    rels = changed_code(root)
    if not rels:
        return ("Codela: no changed code files here (git: changes since this branch left the main branch, committed or "
                "not, and new untracked files; tests and docs left out)."), [], []
    text, ids = lessons_text(rels, files)
    text = f"Changed code files: {', '.join(rels)}\n\n" + text
    hook = hook_script(root)
    if hook and os.environ.get("CLAUDECODE"):      # Claude Code: the hook itself has the change read
        return text + "\n\n" + IN_CLAUDE, ids, []
    if hook:
        print(text + "\n\nCodela is reading your change (up to a minute or so)…", flush=True)      # an agent that stops waiting still has the lessons
        text = ""
        found = careful(root, rels, *hook)
        if found == "later":
            return ("Codela is still reading your change. Run this again in a minute, before you finish.", ids, [])
        if found == []:
            return ("Codela read your change with the code around it: it doesn't make a mistake this repo already learned from. "
                    "No question to answer.", ids, [])
        if found:
            return ("Codela read your change with the code around it, and it looks like it makes a mistake this repo already learned from. "
                    "Look at each place and fix it, or say in your final message why it's right as it is:\n"
                    + "\n".join(f"{i}. {' '.join(l['check'].split())[:600]} → {l.get('file') or ''}" for i, l in enumerate(found, 1)),
                    ids, [l["id"] for l in found if isinstance(l.get("id"), str)])
        text = "Codela couldn't read the change from here (no answer from api.usecodela.com), so check it yourself."
    order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    asks, seen = [], set()
    for rel in rels:
        for k, ls in files.items():
            if k == rel or (k.endswith("/") and rel.startswith(k)):
                for l in ls if isinstance(ls, list) else []:
                    if isinstance(l, dict) and isinstance(l.get("check"), str) and l["check"].strip() \
                            and l.get("id") not in seen:
                        seen.add(l.get("id"))
                        asks.append(l)
    text_of_change = change_text(root, rels) if asks else ""
    hits = {l.get("id"): score(l, text_of_change) for l in asks}
    # only the lessons whose code words the change's code contains, closest first: never padded with the most severe
    matched = sorted((l for l in asks if hits.get(l.get("id"))),
                     key=lambda l: (-hits.get(l.get("id"), 0), order.get(l.get("severity"), 4)))
    pick = matched[:ASK_AT_ONCE]
    rest = len(asks) - len(pick)
    if pick:
        text += ("\n\nBefore you finish, answer each from your diff, in your final message; if any answer is no, fix it "
                 "first (one that isn't about your change: say so):\n" + "\n".join(f"{i}. {' '.join(l['check'].split())} → {l.get('file', '')}"
                                                         for i, l in enumerate(pick, 1)))
        if rest > 0:
            text += (f"\n({rest} other lesson{'s' if rest > 1 else ''} about these files, listed above, "
                     f"{'are' if rest > 1 else 'is'} further from your change: check them only if your change does what "
                     "they warn about.)")
    elif asks:
        text += (f"\n\nCodela: none of the {len(asks)} lesson{'s' if len(asks) > 1 else ''} about these files (listed "
                 "above) is about the code you changed (comments and blank lines don't count), so there's no question "
                 "to answer. Check one only if your change does what it warns about.")
    return text.lstrip("\n"), ids, [l["id"] for l in pick if l.get("id")]


def main(argv):
    if argv[:1] == ["--fix"]:
        print(fix_task(argv[1] if len(argv) > 1 else "", repo_root()))
        return
    if argv[:1] == ["--start"]:
        print(start_fix(argv[1] if len(argv) > 1 else "", repo_root(), "--anyway" in argv))
        return
    if argv[:1] == ["--diff"]:
        root = repo_root()
        try:
            with open(os.path.join(root, ".codela", "anchors.json"), encoding="utf-8") as f:
                files = json.load(f).get("files") or {}
        except Exception:
            files = {}
        text, ids, asked = diff_check(root, files)
        print(text)
        headers = key_header()
        tell_codela(asked, headers, "check")
        tell_codela([i for i in ids if i not in asked], headers)
        return
    paths = [a for a in argv if not a.startswith("-")]
    if not paths:
        print(__doc__.strip().split("\n\n")[1].strip() if "\n\n" in __doc__ else "usage: lessons_for.py FILE...")
        return
    root = repo_root()
    try:
        with open(os.path.join(root, ".codela", "anchors.json"), encoding="utf-8") as f:
            anchors = json.load(f)
    except Exception:
        anchors = {}
    files = anchors.get("files") or {}
    weekly = anchors.get("facts") if isinstance(anchors.get("facts"), dict) else {}
    rels = [r for r in (relative(p, root) for p in paths) if r]
    text, ids = lessons_text(rels, files)
    print(text)
    known = [r for r in rels if weekly.get(r)]
    if known:   # each file's production facts, written into the repo by Codela (read daily): no key needed
        print("\nHow this code behaves in production (measured by Codela over the last week):")
        for r in known:
            for line in weekly[r][:5]:
                print(f"- {r}: {line}" if len(known) > 1 else f"- {line}")
    headers = key_header()
    if headers is None:
        if rels and not known:
            print("\nProduction numbers: none recorded for these files (Codela records the files behind busy, slow or "
                  f"failing pages). {LIVE}")
    elif rels and len(known) < len(rels):
        print("\n" + facts_text(rels, repo_name(root), headers))
    tell_codela(ids, headers)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception as e:   # never get in the agent's way
        print(f"Codela: couldn't read lessons ({e.__class__.__name__}).")
    sys.exit(0)
