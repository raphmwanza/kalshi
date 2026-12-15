<!-- Managed by Codela (usecodela.com). Edits here are replaced on the next update; remove a lesson from the Codela dashboard instead. -->

# Tennis cycle must not call Kalshi unless there is something to trade [medium]

Tennis cycles read scores first and skip Kalshi when idle. Portfolio state is cached and synced every KALSHI_SYNC_SECONDS; only an open market's bid is polled.

## What went wrong
Before this fix, the tennis set-3 cycle used Kalshi for more than buying and cashing out. The fix reverses the order: each cycle reads live scores first. If nothing is actionable and the account has no open tennis position or resting order, the cycle makes no Kalshi calls and logs 'scores only, no Kalshi calls'. Positions and resting orders are cached and refreshed at startup, after an order, and every KALSHI_SYNC_SECONDS (default 60, minimum 1). Balance and the daily win rate are read on that same slow timer, not every BOT_INTERVAL. While a position is open, only that market's bid is polled, for the 35c stop. The resting cash-out line is reconciled on the slow sync. The strategy now wraps its client in KalshiCallCounter, which records every awaited client call so a quiet cycle can prove it made none.

## Why it matters
BOT_INTERVAL can be 30 seconds or less. Reading the portfolio from the exchange every cycle sends a steady stream of calls even when the bot has nothing to do. The commit message states the intended rule: call Kalshi only to trade. New per-cycle exchange reads break that rule. They also undo the guarantee that idle cycles stay quiet, which the call counter exists to check.

## Evidence
- Commit message: 'Call Kalshi only to trade... Read scores first. Skip the exchange when nothing is actionable and no tennis position is open. Poll only an open market's bid between syncs.'
- README addition: 'If nothing is actionable and the account has no open tennis position or resting order, the cycle makes no Kalshi calls (`scores only, no Kalshi calls`).'
- README: 'Balance and the daily win rate are read on that same slow timer, not every `BOT_INTERVAL`.'
- New KalshiCallCounter class: 'Count awaited Kalshi client calls so a quiet cycle can prove it made none.'
- __init__ now wraps the client: self.client = client if isinstance(client, KalshiCallCounter) else KalshiCallCounter(client)
- New _sync_seconds() reads KALSHI_SYNC_SECONDS, defaults to 60 and enforces a minimum of 1.

## Applies when
- Adding or changing logic in the tennis strategy cycle that reads positions, resting orders, balance, win rate or market prices from Kalshi
- Adding a new per-cycle check that would need exchange data
- Changing when the resting cash-out line is reconciled

## Does not apply when
- Placing a buy or cash-out order: those are the intended Kalshi calls, and a sync follows the order
- Polling the bid of a market where the account holds an open position, for the 35c stop
- Choosing the cash-out price: the 99c to 94c change is a strategy choice, not part of this rule

## Ways to fix
- Gate exchange work on the score read. Only touch Kalshi when a score is actionable or a tennis position or resting order is open.
- Read slow-changing account state (positions, resting orders, balance, daily win rate) from the cache. Refresh it at startup, after an order, and on the KALSHI_SYNC_SECONDS timer, never every BOT_INTERVAL.
- When a position is open, limit per-cycle polling to that market's bid.
- Keep calls going through the KalshiCallCounter-wrapped client. Use its recorded calls to confirm that an idle cycle makes none.

## Check before you finish
Answer from your diff; if the answer is no, fix it first: Does every new Kalshi call in this diff run only after a score is actionable or a tennis position or resting order is open, reading cached state otherwise? (idle cycle with no position → no calls)
