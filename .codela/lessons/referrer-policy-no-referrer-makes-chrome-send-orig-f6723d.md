<!-- Managed by Codela (usecodela.com). Edits here are replaced on the next update; remove a lesson from the Codela dashboard instead. -->

# Referrer-Policy no-referrer makes Chrome send Origin: null, breaking the dashboard login Origin check [high]

Referrer-Policy: no-referrer makes Chrome send Origin: null on the login POST, which origin_ok rejects; use same-origin and gate null on Sec-Fetch-Site.

## What went wrong
The dashboard's _nostore helper set `Referrer-Policy: no-referrer` on responses. The commit message says Chrome then sends the literal header `Origin: null` on the login form POST. The comment added in web.py says the login check then rejects it, because origin_ok only treated an empty Origin as missing. The fix changes the policy to `same-origin`. It also accepts a literal `null` Origin only when `Sec-Fetch-Site` is `same-origin` or absent. The CSRF token and the SameSite=Strict cookie are still required, and a cross-site `null` origin still gets a 403.

## Why it matters
A header change that looks like it only tightens privacy stopped real browsers from logging in to the dashboard. The test docstring says production sends `Origin: null`. Fixing it by simply allowing any `null` origin would open a CSRF gap, because sandboxed or cross-site contexts can also send `null`.

## Evidence
- Commit message: "Chrome sends Origin: null when Referrer-Policy is no-referrer. Use same-origin instead, and treat a null Origin as missing only when Sec-Fetch-Site is same-origin or absent. CSRF and SameSite stay required."
- web.py _nostore: `Referrer-Policy` changed from `no-referrer` to `same-origin`, with the comment "no-referrer makes Chrome send Origin: null on this form POST, which the login check then rejects."
- session.py origin_ok: new branch returns True when origin.lower() == "null" and sec-fetch-site is in {"", "same-origin"}
- New test: a null origin with sec-fetch-site cross-site gets 403 "Cross-site request rejected." A null origin without a CSRF token gets 403.

## Applies when
- Changing Referrer-Policy or other security headers set by the dashboard's response helpers
- Editing origin_ok or any Origin/CSRF validation on dashboard form POSTs
- Adding new state-changing form endpoints that rely on the Origin check

## Does not apply when
- Non-browser API clients or the worker loop, which do not go through the dashboard login Origin check
- Purely cosmetic edits to dashboard pages that don't touch response headers or login validation

## Ways to fix
- Keep `Referrer-Policy: same-origin` (not `no-referrer`) on dashboard responses, so same-origin form POSTs still carry a real Origin.
- If the Origin check must handle a literal `null`, accept it only when Sec-Fetch-Site is `same-origin` or missing, and keep rejecting `cross-site`/`same-site`.
- Never loosen the Origin check without keeping the CSRF token and SameSite=Strict cookie requirements. Test the `null` origin with each Sec-Fetch-Site value and without a CSRF token.

## Check before you finish
Answer from your diff; if the answer is no, fix it first: Does this change keep Referrer-Policy at same-origin rather than no-referrer, and accept a literal null Origin only when Sec-Fetch-Site is same-origin or absent? (Origin null with Sec-Fetch-Site cross-site → rejected)
