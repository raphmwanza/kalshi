<!-- Managed by Codela (usecodela.com). Edits here are replaced on the next update; remove a lesson from the Codela dashboard instead. -->

# SofaScore live scores get blocked: keep the Chrome-consistent headers, the ESPN fallback and the no-trade-on-failure ru… [high]

SofaScore can block live-score fetches. Keep the Chrome UA matching curl_cffi impersonation, the optional proxy and ESPN fallback, and open no trades if both fail.

## What went wrong
The tennis strategy relied on SofaScore alone for live set scores. The fix's title says SofaScore blocks live scores, and the README notes Railway's IP gets challenged. The fix makes the request look like a real browser fetch from sofascore.com: curl_cffi Chrome impersonation, Origin and Referer of https://www.sofascore.com, and an explicit Chrome User-Agent. The code comment says Cloudflare rejects a TLS fingerprint that disagrees with the User-Agent. It adds an optional SOFASCORE_PROXY_URL used only for SofaScore. If SofaScore still fails, it maps ESPN's public ATP and WTA scoreboards into the same LiveTennisMatch rows. If both sources fail, the cycle logs it and opens no new trades instead of trading from a missing or leftover score list. The ESPN mapper keeps only matches with status.type.state == "in". It skips doubles (a '/' in a name) and drops in-progress matches with no games recorded, so the strategy never invents a lead.

## Why it matters
This bot places real trades based on the live score. If SofaScore is blocked and nothing falls back, the bot has no scores. If it keeps using an empty or stale score list, it can open positions on information that is wrong.

## Evidence
- Commit message: 'Fall back to ESPN when SofaScore blocks live scores... If both fail, log it and open no new trades.'
- sofascore_client.py comment: 'The User-Agent matches the impersonated Chrome; Cloudflare rejects a fingerprint that disagrees with it.' A Chrome/131 User-Agent was added to _DEFAULT_HEADERS.
- README: 'Set SOFASCORE_PROXY_URL when Railway's IP is challenged... does not open new trades from a missing or leftover score list.'
- New espn_tennis.py keeps only state == 'in' matches, skips doubles and skips matches with no linescores ('The strategy must not invent a lead.')
- ESPN_SCOREBOARDS constant lists the ATP and WTA site.api.espn.com scoreboard URLs.

## Applies when
- Changing how SofaScore requests are made: headers, impersonation profile, User-Agent, proxy
- Changing the live-score source or the order of sources for the tennis strategy
- Changing what a trading cycle does when score fetching fails or returns nothing
- Editing the ESPN scoreboard mapping into LiveTennisMatch

## Does not apply when
- Kalshi API calls or dashboard code unrelated to live score fetching
- Loop pacing and backoff after failures, which an existing lesson covers

## Ways to fix
- Keep the User-Agent consistent with the curl_cffi impersonation profile. If one changes, change the other.
- Keep sending Origin and Referer of https://www.sofascore.com. Route only SofaScore through SOFASCORE_PROXY_URL when it is set.
- Keep a second score source (ESPN's ATP and WTA scoreboards) that returns the same LiveTennisMatch shape. Use it whenever the SofaScore fetch fails.
- When no source returns scores, log it and skip opening new trades for that cycle. Never reuse the previous cycle's list or treat an empty list as real data.
- In fallback mappers, drop matches that are not live, are doubles or have no recorded games, rather than defaulting scores.

## Check before you finish
Answer from your diff; if the answer is no, fix it first: Does my diff keep the SofaScore User-Agent matching the curl_cffi impersonation profile, and skip opening trades when both score sources fail instead of reusing old scores? (empty list → no trades)
