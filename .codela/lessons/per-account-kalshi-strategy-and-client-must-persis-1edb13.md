<!-- Managed by Codela (usecodela.com). Edits here are replaced on the next update; remove a lesson from the Codela dashboard instead. -->

# Per-account Kalshi strategy and client must persist across bot loop cycles [medium]

Tennis runner keeps one strategy/client per account in a process-level cache; rebuilding them each loop cycle wipes the position cache and sync timer.

## What went wrong
The 2s bot loop built a new Kalshi client and TennisSet3Strategy for every account on every cycle, then closed the client in a finally block. All in-memory state on the strategy was thrown away each time, including the cached positions and the sync timer. So the 'sync every N seconds' and 'skip Kalshi when idle' design never took effect. The fix keeps strategies in a module-level _SESSIONS dict keyed by (account name, api key id, sha256 of private key + key path). Each cycle it reuses the cached strategy and only updates per-cycle fields (dry_run, journal, sofascore). When the same account name shows up with a different key, it closes the old client so the old key stops signing. It closes and drops sessions for accounts no longer configured. It does not create a client at all on an idle cycle. In that case it returns score-only stats unless a score is actionable, a sync is due or tennis exposure is cached. Score classification on idle cycles uses a probe strategy built on a null client that raises if touched. The rules banner in run() is now logged once per strategy, since run() repeats on the same object.

## Why it matters
Any state that is meant to cut Kalshi traffic or carry position knowledge between cycles is silently reset if the owning object is rebuilt per cycle. The bot then hits Kalshi every cycle as if freshly started, and the caching and sync-interval settings have no effect. Swapping key material without closing the old client could also leave a client signing with a retired key.

## Evidence
- Commit message: "The 2s loop was building a new client and strategy every cycle, so the position cache and sync timer never survived. Reuse them until the key changes, and do not create a client on an idle score cycle."
- Removed code: `client = client_factory(account)` and `TennisSet3Strategy(...)` inside the per-account loop, with `await client.close()` in `finally` every cycle.
- Added `_SESSIONS: Dict[Tuple[str, str, str], TennisSet3Strategy]`, keyed by name, api_key and a sha256 of private_key + private_key_path (the PEM itself is not stored).
- Added: on the same name with a different key, `_close_strategy(old)` is called, with the comment 'the old client must not keep signing'.
- Added `_drop_retired_sessions(active_keys)` to close strategies for accounts no longer in the list.
- Idle path returns None (no client) unless `_matches_need_kalshi`, `_sync_due()` or `_has_cached_tennis_exposure()`; prints 'scores only, no Kalshi calls'.
- Added `reset_account_sessions()` so tests don't leak cached sessions between cases.
- tennis_set3.run() now guards its rules banner with `_rules_logged`, since run() is called repeatedly on the same object.

## Applies when
- Changing the tennis runner loop or how accounts get their Kalshi client and strategy
- Adding in-memory state (caches, timers, counters) to TennisSet3Strategy or the Kalshi client that should outlive one cycle
- Changing account key handling or how accounts are added or removed between cycles
- Writing tests that run multiple cycles through the runner

## Does not apply when
- Code that runs once per process or once per request outside the bot loop
- Stateless helpers where rebuilding per call has no cached state to lose
- Deliberately forcing a fresh session after an account's key material changes

## Ways to fix
- Keep long-lived per-account objects in a process-level cache keyed by account identity and a hash of the key material, never the raw secret, and reuse them across cycles.
- On reuse, update only the per-cycle inputs (dry-run flag, journal, score source) instead of reconstructing the object.
- When key material changes for an account name, or an account disappears, close the old client and evict it so a retired key stops signing.
- Decide whether Kalshi is needed (actionable score, sync due, cached exposure) before constructing a client; classify scores with a network-free stand-in.
- Guard per-start side effects such as banner logging so they run once per object, not once per cycle, and give tests a way to clear the cache.

## Check before you finish
Answer from your diff; if the answer is no, fix it first: Does this change reuse cached per-account clients and strategies across cycles instead of rebuilding them each loop, with no state wiped on idle cycles?
