<!-- Managed by Codela (usecodela.com). Edits here are replaced on the next update; remove a lesson from the Codela dashboard instead. -->

# Production lessons for this repo (from Codela)

Each line is a rule learned from a real production incident in this repo. Follow it whenever your change touches what it describes, and open the lesson's file for the evidence and ways to fix it before changing that code.

If a lesson changed what you wrote, add a line to the pull request description naming its file, e.g. `Codela: kalshi-request-signing-must-support-both-ed25519-a-4cb55e`, so the team can see which lessons are working. Only for lessons that changed your code.

If Codela's `production_facts` tool is available to you, call it with the files you're about to change before you change a request handler, a database query or calls to another service, and keep busy, slow paths fast.

Before you change a file, run `python3 .codela/lessons_for.py <the files>`: it shows the lessons about those files and, where Codela has access, how that code behaves in production.

1. [high] Kalshi keys can be Ed25519 (dashboard default) or RSA. Sign timestamp+METHOD+path (no query) with Ed25519 directly, or with RSA-PSS SHA-256. → `.codela/lessons/kalshi-request-signing-must-support-both-ed25519-a-4cb55e.md`
2. [high] SofaScore can block live-score fetches. Keep the Chrome UA matching curl_cffi impersonation, the optional proxy and ESPN fallback, and open no trades if both fail. → `.codela/lessons/sofascore-live-scores-get-blocked-keep-the-chrome--e697b3.md`
3. [high] Referrer-Policy: no-referrer makes Chrome send Origin: null on the login POST, which origin_ok rejects; use same-origin and gate null on Sec-Fetch-Site. → `.codela/lessons/referrer-policy-no-referrer-makes-chrome-send-orig-f6723d.md`
4. [medium] Tennis cycles read scores first and skip Kalshi when idle. Portfolio state is cached and synced every KALSHI_SYNC_SECONDS; only an open market's bid is polled. → `.codela/lessons/tennis-cycle-must-not-call-kalshi-unless-there-is--52c647.md`
5. [medium] Behind Railway's edge proxy, the request Host is the internal upstream. Origin/CSRF checks must also accept X-Forwarded-Proto+Host or DASHBOARD_PUBLIC_URL. → `.codela/lessons/railway-proxy-host-not-browser-origin-b87f08.md`
6. [medium] The bot loop needs at least a 1s pause and doubling backoff up to 60s after failed cycles, Kalshi 429s or SofaScore 403s; never a fixed sleep. → `.codela/lessons/tennis-compounder-loop-must-enforce-a-minimum-paus-bcbd27.md`
