#!/usr/bin/env python3
"""Codela: show this repo's production lessons to the coding agent when it opens or edits the code they're about.

Claude Code runs this before it reads or edits a file (a PreToolUse hook in .claude/settings.json). It looks the file
up in .codela/anchors.json, which Codela keeps up to date with the lessons in .codela/lessons/:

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
                    r"\b(python3?|node|ruby)\b|\bgit\s+(apply|checkout|restore)\b")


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
    root = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    if tool != "Bash" and tool != "Read" and tool not in TOOLS_EDIT:
        return
    with open(os.path.join(root, ".codela", "anchors.json"), encoding="utf-8") as f:
        files = json.load(f).get("files") or {}
    if tool == "Bash":
        command = str(args.get("command") or "")
        rels = named_files(command, files, root)
        kind = "write" if WRITES.search(command) else "read"
    else:
        path = args.get("file_path") or args.get("notebook_path") or ""
        if not path:
            return
        rel = os.path.relpath(os.path.abspath(os.path.join(root, path)), root).replace(os.sep, "/")
        rels = [rel] if not rel.startswith("../") else []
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
