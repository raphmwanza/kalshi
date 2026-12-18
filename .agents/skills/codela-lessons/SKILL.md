---
name: codela-lessons
description: Use before changing or adding code in this repo, and again before you finish. Shows the production lessons Codela learned about the files you'll touch and how that code behaves in production, then checks your finished change against them.
---

# Codela: lessons for the files you change

This repo's production mistakes are recorded as lessons by Codela (usecodela.com). Before you edit a file, or add one
next to it, run:

```bash
python3 .codela/lessons_for.py path/to/file.py [more files]
```

- Follow every lesson it prints. Open the lesson's file (`.codela/lessons/…`) for the evidence and ways to fix it.
- If it prints production numbers, keep busy and slow paths fast: no new network calls or heavy queries on them.
- Before you finish (required, also after you commit): run `python3 .codela/lessons_for.py --diff` and answer each
  question it prints in your final message, from your diff; if an answer is no, fix that first.
- If you can't run commands (no copy of the repo), open the lesson files about the code you changed and answer each
  one's "Check before you finish" question in your final message instead.
- If a lesson changed your code, add a line `Codela: <lesson file name>` to the pull request description.

Managed by Codela: edits here are replaced on the next update. Delete this folder and Codela won't add it again.
