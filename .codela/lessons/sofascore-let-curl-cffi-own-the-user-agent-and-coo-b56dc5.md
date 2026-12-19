<!-- Managed by Codela (usecodela.com). Edits here are replaced on the next update; remove a lesson from the Codela dashboard instead. -->

# SofaScore: let curl_cffi own the User-Agent and cool down SofaScore alone after a 403 [medium]

Don't hardcode a User-Agent over curl_cffi impersonation (mismatch causes a 403); after a block, pause only SofaScore with growing backoff while ESPN keeps running.

## What went wrong
The SofaScore client sent a hardcoded Chrome/131 User-Agent while impersonating the generic "chrome" target in curl_cffi. Per the fix's comment, a hardcoded older UA on top of a newer impersonation is itself a 403. On a 403/429/503 the client just returned failure, so the next cycle hit SofaScore again and got the same 403 every cycle. The fix drops the User-Agent from the default headers so curl_cffi sets the one that matches the TLS fingerprint. It tries a list of impersonation targets (chrome152, chrome131, chrome) and moves to the next only when the installed build doesn't know a target. It tries three SofaScore hosts in order. After a block or all-host failure it pauses SofaScore with doubling backoff (30s up to 300s), resets on success, and keeps ESPN running each cycle in the meantime.

## Why it matters
Live tennis scores drive trading decisions. A fingerprint mismatch gets every SofaScore request blocked by Cloudflare. Retrying a blocked source every cycle wastes the cycle and keeps it challenged. Pausing the whole loop would also stop the ESPN fallback that keeps scores flowing.

## Evidence
- Commit: 'Back off SofaScore after a Cloudflare challenge and keep ESPN live.' / 'pause SofaScore only so a 403 is not repeated every cycle. ESPN still runs.'
- Removed hardcoded 'User-Agent: ... Chrome/131.0.0.0 ...' from _DEFAULT_HEADERS, which had been used with _IMPERSONATE = "chrome"
- New comment: 'Let curl_cffi set the User-Agent that belongs to this TLS fingerprint. A hardcoded older UA on top of a newer impersonation is itself a 403.'
- Added _SOFASCORE_BACKOFF_START = 30.0, _SOFASCORE_BACKOFF_MAX = 300.0; _note_sofascore_blocked doubles the backoff, _note_sofascore_ok resets it
- get_live_tennis_matches skips _load_sofascore while sofascore_in_backoff() and goes straight to ESPN
- SOFASCORE_LIVE_URLS tries api.sofascore.com, www.sofascore.com/api, api.sofascore.app; comment notes datacenter IPs are often Turnstile-challenged on all of them and the proxy is the way through

## Applies when
- Editing request headers or impersonation settings for SofaScore (curl_cffi) requests
- Changing how the live-score fetch reacts to 403/429/503 or other SofaScore failures
- Adding another blockable score source alongside ESPN

## Does not apply when
- Kalshi API calls or other clients not using curl_cffi impersonation
- ESPN scoreboard fetching itself, which is not put into cooldown

## Ways to fix
- Do not set a User-Agent header on curl_cffi requests that use impersonate. Let the library supply the UA that matches the fingerprint. If you pin a target, fall back through a list only when the build lacks that target.
- Track a per-source cooldown (monotonic retry-at time with doubling backoff, capped) for SofaScore. Reset it on success. While it is cooling down, skip SofaScore and use ESPN instead of stalling the loop.
- Treat 403/429/503, non-200, empty bodies and non-JSON as host failures and try the next SofaScore host before declaring SofaScore blocked. Keep the optional proxy for when every host returns 403.

## Check before you finish
Answer from your diff; if the answer is no, fix it first: Does this change avoid setting a User-Agent header on curl_cffi requests that use impersonate, and back off only SofaScore after a 403/429/503? (no UA set in headers → yes)
