"""Fund a qualifying tennis buy from the primary Predictions account."""
import asyncio
import hashlib
import sqlite3
import uuid
from contextlib import closing

import httpx


async def fund_tennis_buy(client, market, required_cents):
    index = market.get("exchange_index")
    if index is None:
        detail = await client.get_market(market["ticker"])
        index = detail["market"].get("exchange_index")
    if index != 3:
        raise ValueError("Automatic funding requires a verified tennis market on exchange 3")

    # Compose runs in the persistent /state mount. Keep the same transfer ID
    # across timeouts, process restarts and overlapping calls for this key.
    account = hashlib.sha256(client.api_key.encode()).hexdigest()
    with closing(sqlite3.connect("tennis_funding.db")) as db:
        db.execute("CREATE TABLE IF NOT EXISTS pending (account TEXT PRIMARY KEY, "
                   "transfer_id TEXT NOT NULL, cents INTEGER NOT NULL, target INTEGER NOT NULL)")
        balance = (await client.get_balance(exchange_index=3))["balance"]
        pending = db.execute("SELECT transfer_id, cents, target FROM pending WHERE account=?",
                             (account,)).fetchone()
        if pending and balance >= pending[2]:
            with db:
                db.execute("DELETE FROM pending WHERE transfer_id=?", (pending[0],))
            pending = None
        if balance >= required_cents and not pending:
            return
        if not pending:
            shortfall = required_cents - balance
            available = (await client.get_balance(exchange_index=0))["balance"]
            if available < shortfall:
                raise ValueError("Default exchange cash cannot cover the tennis order shortfall")
            with db:
                db.execute("INSERT OR IGNORE INTO pending VALUES (?, ?, ?, ?)",
                           (account, str(uuid.uuid4()), shortfall, required_cents))
            pending = db.execute("SELECT transfer_id, cents, target FROM pending WHERE account=?",
                                 (account,)).fetchone()
        transfer_id, cents, target = pending
        try:
            await client.transfer_to_tennis(cents, transfer_id)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status != 409:
                if 400 <= status < 500 and status not in (408, 429):
                    with db:
                        db.execute("DELETE FROM pending WHERE transfer_id=?", (transfer_id,))
                raise
            # A duplicate UUID cannot enqueue a second transfer. Check credit.
        for delay in (0, 0.5, 1):
            if delay:
                await asyncio.sleep(delay)
            balance = (await client.get_balance(exchange_index=3))["balance"]
            if balance >= target:
                with db:
                    db.execute("DELETE FROM pending WHERE transfer_id=?", (transfer_id,))
                print(f"Tennis funding confirmed: ${cents / 100:.2f} from exchange 0 to 3", flush=True)
                if balance >= required_cents:
                    return
                break
        raise RuntimeError("Waiting for sufficient confirmed tennis exchange cash; buy deferred")
