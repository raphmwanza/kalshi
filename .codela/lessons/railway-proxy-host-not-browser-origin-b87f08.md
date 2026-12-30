<!-- Managed by Codela (usecodela.com). Edits here are replaced on the next update; remove a lesson from the Codela dashboard instead. -->

# railway-proxy-host-not-browser-origin [medium]

Behind Railway's edge proxy, the request Host is the internal upstream. Origin/CSRF checks must also accept X-Forwarded-Proto+Host or DASHBOARD_PUBLIC_URL.

## What went wrong
The dashboard's origin_ok compared the browser's Origin header only against https://{Host} and http://{Host}. On Railway the edge proxy forwards requests with Host set to the internal upstream, not the public domain. Every login POST from a browser on the public URL was therefore treated as cross-site and rejected. The fix builds a set of allowed origins from four sources: Host, X-Forwarded-Proto paired with the first X-Forwarded-Host value, and the optional DASHBOARD_PUBLIC_URL env var. It also drops the default ports that browsers omit from Origin. A rejection is logged with the Origin, Host and X-Forwarded-Host values (newlines stripped, length clipped), never the password or cookie. uvicorn is run with proxy headers enabled. The README notes forwarded_allow_ips=* is trusted because the edge proxy is the only public path. The CSRF token is still required on every form.

## Why it matters
Users could not log in to the deployed dashboard at all. Locally Host matches Origin, so the check passed in development and only failed in production behind the proxy.

## Evidence
- Commit message: "The edge proxy's Host header is the internal upstream, so the browser Origin was rejected as cross-site."
- Old origin_ok returned `origin == f"https://{host}" or origin == f"http://{host}"` using only the Host header
- Fix adds _origin_for(forwarded_proto, forwarded_host) using the first comma-separated X-Forwarded-Host value, plus dashboard_public_origin() from DASHBOARD_PUBLIC_URL
- README: "Behind Railway, the browser Origin is the public URL and `Host` is often the private upstream" and the process trusts forwarded headers (`forwarded_allow_ips=*`)
- Rejections are now logged at warning with clipped Origin/Host/X-Forwarded-Host values, not the password or cookie

## Applies when
- Writing or changing any check that compares the request's Host, URL or scheme with a browser-supplied value (Origin, Referer, redirect targets) in the dashboard/journal web service
- Building absolute URLs or scheme-dependent logic in a service deployed behind Railway's edge proxy
- Changing how the dashboard's uvicorn server is launched (proxy header settings)

## Does not apply when
- Requests without an Origin header (origin_ok already allows them; the CSRF token still applies)
- The trading worker or other code paths that do not serve browser forms
- Local runs where the browser talks to the server directly and Host equals the public origin

## Ways to fix
- Derive the public origin from X-Forwarded-Proto plus the first X-Forwarded-Host value, and allow an explicit DASHBOARD_PUBLIC_URL override, instead of trusting Host alone
- Normalise candidate origins: lowercase the scheme, strip default :443/:80 ports, and reject malformed hosts before comparing
- Run uvicorn with proxy headers enabled so the forwarded scheme and host are visible. Only trust them because the edge proxy is the sole public path
- Log rejected origin checks with sanitised, length-clipped header values (never passwords or cookies) so proxy mismatches are diagnosable
- Keep the CSRF token requirement independent of the origin check

## Check before you finish
Answer from your diff; if the answer is no, fix it first: Does the origin check accept X-Forwarded-Proto plus X-Forwarded-Host (or DASHBOARD_PUBLIC_URL) in addition to Host, rather than comparing the Origin only against Host?
