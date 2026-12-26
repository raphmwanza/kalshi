<!-- Managed by Codela (usecodela.com). Edits here are replaced on the next update; remove a lesson from the Codela dashboard instead. -->

# Production lessons for this repo (from Codela)

Each line is a rule learned from a real production incident in this repo. Follow it whenever your change touches what it describes, and open the lesson's file for the evidence and ways to fix it before changing that code.

If a lesson changed what you wrote, add a line to the pull request description naming its file, e.g. `Codela: kalshi-request-signing-must-support-both-ed25519-a-4cb55e`, so the team can see which lessons are working. Only for lessons that changed your code.

Before you change a file, run `python3 .codela/lessons_for.py <the files>`: it shows the lessons about those files and, when Codela has measured it, how that code behaves in production (no key needed). Before you finish, a required last step even after you commit: run `python3 .codela/lessons_for.py --diff` and answer each question it prints in your final message; fix any that's a no. If you can't run commands (no copy of the repo, e.g. editing through a GitHub connector), open the lesson files about the code you changed and answer each one's "Check before you finish" question in your final message instead.

1. [high] Kalshi keys can be Ed25519 (dashboard default) or RSA. Sign timestamp+METHOD+path (no query) with Ed25519 directly, or with RSA-PSS SHA-256. → `.codela/lessons/kalshi-request-signing-must-support-both-ed25519-a-4cb55e.md`
2. [high] SofaScore can block live-score fetches. Keep the Chrome UA matching curl_cffi impersonation, the optional proxy and ESPN fallback, and open no trades if both fail. → `.codela/lessons/sofascore-live-scores-get-blocked-keep-the-chrome--e697b3.md`
3. [high] Referrer-Policy: no-referrer makes Chrome send Origin: null on the login POST, which origin_ok rejects; use same-origin and gate null on Sec-Fetch-Site. → `.codela/lessons/referrer-policy-no-referrer-makes-chrome-send-orig-f6723d.md`
4. [medium] Don't hardcode a User-Agent over curl_cffi impersonation (mismatch causes a 403); after a block, pause only SofaScore with growing backoff while ESPN keeps running. → `.codela/lessons/sofascore-let-curl-cffi-own-the-user-agent-and-coo-b56dc5.md`
5. [medium] Tennis runner keeps one strategy/client per account in a process-level cache; rebuilding them each loop cycle wipes the position cache and sync timer. → `.codela/lessons/per-account-kalshi-strategy-and-client-must-persis-1edb13.md`
6. [medium] Tennis cycles read scores first and skip Kalshi when idle. Portfolio state is cached and synced every KALSHI_SYNC_SECONDS; only an open market's bid is polled. → `.codela/lessons/tennis-cycle-must-not-call-kalshi-unless-there-is--52c647.md`
7. [medium] Behind Railway's edge proxy, the request Host is the internal upstream. Origin/CSRF checks must also accept X-Forwarded-Proto+Host or DASHBOARD_PUBLIC_URL. → `.codela/lessons/railway-proxy-host-not-browser-origin-b87f08.md`
8. [medium] The bot loop needs at least a 1s pause and doubling backoff up to 60s after failed cycles, Kalshi 429s or SofaScore 403s; never a fixed sleep. → `.codela/lessons/tennis-compounder-loop-must-enforce-a-minimum-paus-bcbd27.md`
