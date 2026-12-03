import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from src.clients.kalshi_client import KalshiClient
from src.clients.tennis_funding import fund_tennis_buy


def test_live_funding_moves_only_shortfall_and_verifies_credit(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    client = Mock(api_key="fixture")
    client.get_balance = AsyncMock(side_effect=[{"balance": 1}, {"balance": 999}, {"balance": 449}])
    client.transfer_to_tennis = AsyncMock()
    asyncio.run(fund_tennis_buy(client, {"exchange_index": 3}, 449))
    cents, transfer_id = client.transfer_to_tennis.await_args.args
    assert cents == 448
    transport = Mock(_request_once=AsyncMock())
    asyncio.run(KalshiClient.transfer_to_tennis(transport, cents, transfer_id))
    payload = transport._request_once.await_args.args[3]
    assert payload["amount"] == 44800
    assert (payload["source_exchange_shard"], payload["destination_exchange_shard"]) == (0, 3)


def test_timeout_reuses_transfer_id_and_already_funded_skips(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    client = Mock(api_key="fixture")
    client.get_balance = AsyncMock(side_effect=[{"balance": x} for x in (1, 999, 1, 449, 449)])
    client.transfer_to_tennis = AsyncMock(side_effect=[TimeoutError(), {}])
    market = {"exchange_index": 3}
    with pytest.raises(TimeoutError):
        asyncio.run(fund_tennis_buy(client, market, 449))
    asyncio.run(fund_tennis_buy(client, market, 449))
    asyncio.run(fund_tennis_buy(client, market, 449))
    first, second = client.transfer_to_tennis.await_args_list
    assert first == second


def test_insufficient_source_cash_sends_no_transfer(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    client = Mock(api_key="fixture", transfer_to_tennis=AsyncMock())
    client.get_balance = AsyncMock(side_effect=[{"balance": 1}, {"balance": 300}])
    with pytest.raises(ValueError, match="shortfall"):
        asyncio.run(fund_tennis_buy(client, {"exchange_index": 3}, 449))
    client.transfer_to_tennis.assert_not_awaited()
