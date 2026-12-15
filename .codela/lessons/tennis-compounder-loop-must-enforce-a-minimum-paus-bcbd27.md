<!-- Managed by Codela (usecodela.com). Edits here are replaced on the next update; remove a lesson from the Codela dashboard instead. -->

# Tennis/compounder loop must enforce a minimum pause and back off on failures, 429s and SofaScore blocks [medium]

The bot loop needs at least a 1s pause and doubling backoff up to 60s after failed cycles, Kalshi 429s or SofaScore 403s; never a fixed sleep.

## What went wrong
The continuous loops for the tennis and safe-compounder strategies in cli.py caught any cycle exception, printed it, and then slept exactly `interval` seconds before trying again. The interval was taken as-is, and nothing reacted to failures, Kalshi HTTP 429s or SofaScore blocks. The fix keeps a failure counter. A cycle counts as a failure when it raises or returns stats with `needs_backoff`, and the counter resets on success. The pause goes through `_pause_for_next_cycle(interval, failures)` from a loop_pace helper, which enforces MIN_LOOP_PAUSE_SECONDS (1s). Per the README, it doubles the wait up to 60s after a failed cycle, a 429, or a SofaScore block/403. `BOT_INTERVAL` is now parsed as a float: 0 and fractions are accepted and negatives are rejected.

## Why it matters
The worker runs under Railway with restartPolicyType ALWAYS and can be set to very short intervals. A fixed-interval retry keeps hitting a rate-limited Kalshi API or a blocking SofaScore at full speed. That prolongs the rate limiting or block while the bot holds live positions.

## Evidence
- Old loop: `except Exception as exc: print(f"Cycle {cycle} failed: {exc}. Continuing after {interval}s.")` followed by an unconditional `await asyncio.sleep(interval)`
- New loop tracks `failures`, sets `stats = {"needs_backoff": True}` on exception, honours `stats.get("needs_backoff")` from `_run_once`, and calls `_pause_for_next_cycle(interval, failures)`
- README: 'The process still pauses at least 1 second, and after a failed cycle, a Kalshi 429, or a SofaScore block/403 the wait doubles up to 60 seconds'
- Commit message: 'Fix tennis order safety, stops, and Railway loop pacing'

## Applies when
- Editing the `_run_forever` loops in cli.py or adding a new looping strategy
- Changing how BOT_INTERVAL or `--interval` is parsed or applied
- Adding a new external data source or Kalshi call whose rate-limit or block responses should slow the loop

## Does not apply when
- One-shot (non-loop) runs of a strategy
- Changes to strategy logic that make no external calls and don't affect cycle outcome reporting

## Ways to fix
- Route every inter-cycle wait through the shared loop_pace pause instead of calling asyncio.sleep(interval) directly
- Have cycle functions report `needs_backoff` when they hit a Kalshi 429 or SofaScore 403/block, and treat raised exceptions the same way
- Keep the 1s floor even when the configured interval is 0 or fractional, and reset the failure count only after a clean cycle

## Check before you finish
Answer from your diff; if the answer is no, fix it first: Does every inter-cycle wait in the looping strategy go through the shared loop_pace pause with a failure counter, rather than a direct fixed sleep of interval?
