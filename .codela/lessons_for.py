#!/usr/bin/env python3
"""Codela: what this repo learned in production about the files you're about to change.

    python3 .codela/lessons_for.py app/payments.py web/src/cart.ts
    python3 .codela/lessons_for.py --diff
    python3 .codela/lessons_for.py --fix <task id>

Prints the lessons about those files and how that code behaves in production (requests, speed, errors, database
calls), both from .codela/anchors.json, which Codela keeps up to date: no key, no sign-in, no network. Codela records
production numbers for the files behind busy, slow or failing pages.

For agents that can't run Codela's before-edit hook or its MCP tool (Codex cloud, other agents): run it before you
change a file. A Codela key made earlier still works (CODELA_KEY, or a Claude Code cloud session's network secret): then
files without recorded numbers are also looked up live, and the key goes to api.usecodela.com and nowhere else. New keys
aren't made any more: for live numbers, sign in to Codela's production_facts tool from Claude Code, Cursor or Codex on
your computer (https://usecodela.com/docs/agent-tools).

`--diff`, before you finish: the lessons about the code files you changed (git: changed against the last commit, staged
or not, and new untracked files), and each one's check question to answer from your diff; fix what's a no.

`--fix <id>` prints one open production problem's task (a fix task, or one to look into), as Codela has it now, with the
repo's report token from anchors.json (it reads that repo's open problems only; no key); without Codela, the copy in
.codela/fixes/<id>.md. Codela's reminder names the id when it tells the agent about a problem this copy doesn't have yet.
Standard library only. Managed by Codela (usecodela.com): edits here are replaced on the next update.
"""
import json
import os
import re
import subprocess
import sys

API = "https://api.usecodela.com/mcp"
PROBLEMS_API = "https://api.usecodela.com/api/agent/open-problems"
TIMEOUT = 20
DOCS = "https://usecodela.com/docs/agent-tools"   # signing in to the production_facts tool from a local agent
# Where live numbers come from now: new keys aren't made any more (Dec 2026), so never send an agent to set one up.
LIVE = ("For live numbers on any file, sign in to Codela's production_facts tool from Claude Code, Cursor or Codex on "
        f"your computer ({DOCS}); cloud sessions can't sign in.")
# Production code, for --diff: not tests, docs, or the agents' and Codela's own files (as in before_edit.py).
CODE_EXT = re.compile(r"\.(?:py|pyi|ipynb|ts|tsx|js|jsx|mjs|cjs|vue|svelte|go|rb|java|kt|kts|scala|rs|php|cs|swift|c|h|cc|"
                      r"cpp|hpp|m|mm|ex|exs|erl|clj|dart|lua|sql)$", re.I)
NOT_CODE = re.compile(r"(?:^|/)(?:\.codela|\.claude|\.codex|\.agents|\.cursor|\.github|docs?|tests?|__tests__|spec)/"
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


def changed_code(root):
    """The code files changed in this copy of the repo: against the last commit (staged or not) and new untracked ones."""
    out = []
    for args in (["diff", "--name-only", "--relative", "HEAD"], ["ls-files", "--others", "--exclude-standard"]):
        try:
            r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=10)
        except Exception:
            continue
        if r.returncode == 0:
            out += [x.strip() for x in r.stdout.splitlines()[:2000] if x.strip()]
    return [r for i, r in enumerate(out) if r not in out[:i] and CODE_EXT.search(r) and not NOT_CODE.search(r)
            and os.path.exists(os.path.join(root, r))]


def diff_check(root, files):
    """--diff: (text, lesson ids, ids whose check question was printed) for the code files changed here."""
    rels = changed_code(root)
    if not rels:
        return ("Codela: no changed code files here (git: changes against the last commit and new untracked files; "
                "tests and docs left out)."), [], []
    text, ids = lessons_text(rels, files)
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
    asks.sort(key=lambda l: order.get(l.get("severity"), 4))
    if asks:
        text += ("\n\nBefore you finish, answer each from your diff; if any answer is no, fix it first (one that isn't "
                 "about your change: say so):\n" + "\n".join(f"{i}. {' '.join(l['check'].split())} → {l.get('file', '')}"
                                                         for i, l in enumerate(asks, 1)))
    return f"Changed code files: {', '.join(rels)}\n\n" + text, ids, [l["id"] for l in asks if l.get("id")]


def main(argv):
    if argv[:1] == ["--fix"]:
        print(fix_task(argv[1] if len(argv) > 1 else "", repo_root()))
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
