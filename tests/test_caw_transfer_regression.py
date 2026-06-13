import json
from types import SimpleNamespace

import pytest

from backend.app import caw as caw_module
from backend.app.agents.tools import AgentToolFactory
from backend.app.caw import CAWWallet
from backend.app.config import AppConfig, ProtocolSettings, WalletSettings
from backend.app.db import Database
from backend.app.defi.aave import AaveAdapter
from backend.app.defi.uniswap import UniswapV3Adapter
from backend.app.events import EventBus


class _FakeCawClient:
    calls = []

    def __init__(self, base_url, api_key):
        self.base_url = base_url
        self.api_key = api_key

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def transfer_tokens(self, *args, **kwargs):
        self.calls.append({"args": args, "kwargs": kwargs, "api_key": self.api_key})
        return {"status": "submitted", "transaction_hash": "0xabc"}


@pytest.mark.asyncio
async def test_caw_transfer_tokens_uses_pact_key_without_pact_id(monkeypatch):
    _FakeCawClient.calls = []
    monkeypatch.setattr(caw_module, "_load_client_class", lambda: _FakeCawClient)
    wallet = CAWWallet(WalletSettings(role="yield_optimizer", api_url="https://example.invalid", api_key="owner-key", wallet_id="wallet-1"))

    result = await wallet.transfer_tokens(
        "pact-key",
        "pact-1",
        "SETH",
        "SETH",
        "0x00000000000000000000000000000000000000aa",
        "0.01",
        "req-1",
        src_addr="0x00000000000000000000000000000000000000bb",
        description="转给 LP Manager",
    )

    assert result["status"] == "submitted"
    assert _FakeCawClient.calls == [
        {
            "args": ("wallet-1",),
            "kwargs": {
                "chain_id": "SETH",
                "dst_addr": "0x00000000000000000000000000000000000000aa",
                "src_addr": "0x00000000000000000000000000000000000000bb",
                "token_id": "SETH",
                "amount": "0.01",
                "request_id": "req-1",
                "description": "转给 LP Manager",
            },
            "api_key": "pact-key",
        }
    ]


class _TransferWallet:
    def __init__(self):
        self.calls = []

    async def transfer_tokens(self, pact_api_key, pact_id, chain_id, token_id, destination, amount, req, src_addr="", description=""):
        self.calls.append(
            {
                "pact_api_key": pact_api_key,
                "pact_id": pact_id,
                "chain_id": chain_id,
                "token_id": token_id,
                "source_address": src_addr,
                "destination": destination,
                "amount": amount,
                "request_id": req,
                "description": description,
            }
        )
        return {"status": "submitted", "transaction_hash": "0xabc"}


@pytest.mark.asyncio
async def test_transfer_tool_resolves_lp_manager_destination(tmp_path):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    wallet = _TransferWallet()
    lp_address = "0x00000000000000000000000000000000000000aa"
    wallets = SimpleNamespace(
        lp_address=lp_address,
        yield_address="0x00000000000000000000000000000000000000bb",
        for_role=lambda role: wallet,
    )
    settings = ProtocolSettings(native_token_id="SETH")
    factory = AgentToolFactory(AppConfig(protocols=settings), db, EventBus(), wallets, AaveAdapter(settings), UniswapV3Adapter(settings))

    result = json.loads(await factory.transfer_from_yield("pact-1", "pact-key", "SETH", "lp_manager", "0.01", "转给 LP Manager"))
    transaction = db.get_transaction(result["tx_request_id"])

    assert result["success"] is True
    assert wallet.calls[0]["source_address"] == wallets.yield_address
    assert wallet.calls[0]["destination"] == lp_address
    assert transaction["payload"]["source_address"] == wallets.yield_address
    assert transaction["payload"]["destination"] == lp_address
    assert transaction["payload"]["requested_destination"] == "lp_manager"


@pytest.mark.asyncio
async def test_find_pact_does_not_reuse_transfer_pact_below_requested_amount(tmp_path):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    wallet = SimpleNamespace(get_pact=lambda pact_id: {"status": "active", "api_key": "pact-key"})

    async def get_pact(pact_id):
        return {"status": "active", "api_key": "pact-key"}

    wallet.get_pact = get_pact
    lp_address = "0x00000000000000000000000000000000000000aa"
    wallets = SimpleNamespace(
        lp_address=lp_address,
        yield_address="0x00000000000000000000000000000000000000bb",
        for_role=lambda role: wallet,
    )
    settings = ProtocolSettings(native_token_id="SETH")
    factory = AgentToolFactory(AppConfig(protocols=settings), db, EventBus(), wallets, AaveAdapter(settings), UniswapV3Adapter(settings))
    policy = factory._policies_for("yield_optimizer", "transfer_to_lp", "0.11")
    db.upsert_pact("yield_optimizer", "转账给 LP", "active", "intent", policy, factory._completion_for("transfer_to_lp"), external_pact_id="pact-1")

    result = json.loads(await factory.find_yield_pact("transfer_to_lp", "0.1101"))

    assert result["found"] is False
