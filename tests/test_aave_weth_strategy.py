import json
from types import SimpleNamespace

import pytest
from eth_utils import keccak

from backend.app.agents.tools import AgentToolFactory
from backend.app.config import AppConfig, ProtocolSettings
from backend.app.db import Database
from backend.app.defi.aave import AaveAdapter
from backend.app.defi.uniswap import UniswapV3Adapter
from backend.app.events import EventBus


def test_aave_weth_gateway_calldata_selectors():
    adapter = AaveAdapter(ProtocolSettings())
    user = "0x0000000000000000000000000000000000000001"
    assert adapter.build_deposit_eth_calldata(user).startswith("0x" + keccak(text="depositETH(address,address,uint16)")[:4].hex())
    assert adapter.build_withdraw_eth_calldata(123, user).startswith("0x" + keccak(text="withdrawETH(address,uint256,address)")[:4].hex())


@pytest.mark.asyncio
async def test_prepare_aave_weth_deposit_uses_gateway_value(tmp_path):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    settings = ProtocolSettings()
    wallets = SimpleNamespace(yield_address="0x0000000000000000000000000000000000000001")
    factory = AgentToolFactory(AppConfig(protocols=settings), db, EventBus(), wallets, AaveAdapter(settings), UniswapV3Adapter(settings))

    result = json.loads(await factory.prepare_aave_deposit_eth("0.01"))
    call = result["calls"][0]
    assert call["contract"] == settings.aave_weth_gateway
    assert call["value"] == "10000000000000000"
    assert call["calldata"].startswith("0x" + keccak(text="depositETH(address,address,uint16)")[:4].hex())


def test_aave_weth_policy_targets_gateway_and_atoken(tmp_path):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    settings = ProtocolSettings()
    factory = AgentToolFactory(AppConfig(protocols=settings), db, EventBus(), SimpleNamespace(), AaveAdapter(settings), UniswapV3Adapter(settings))

    policy = factory._policies_for("yield_optimizer", "aave_weth", "1")[0]
    targets = {item["contract_addr"] for item in policy["rules"]["when"]["target_in"]}
    assert settings.aave_weth_gateway.lower() in targets
    assert settings.aave_weth_address.lower() in targets
    assert settings.aave_weth_a_token.lower() in targets
    assert settings.aave_pool.lower() in targets


def test_agent_transfer_to_lp_policy_uses_seth_and_single_tx_completion(tmp_path):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    settings = ProtocolSettings(native_token_id="SETH", caw_usdc_token_id="SETH_USDC")
    wallets = SimpleNamespace(lp_address="0x00000000000000000000000000000000000000aa")
    factory = AgentToolFactory(AppConfig(protocols=settings), db, EventBus(), wallets, AaveAdapter(settings), UniswapV3Adapter(settings))

    policy = factory._policies_for("yield_optimizer", "transfer_to_lp", "0.01")[0]

    assert policy["name"] == "yield-to-lp-seth"
    assert policy["rules"]["when"]["token_in"] == [{"chain_id": "SETH", "token_id": "SETH"}]
    assert policy["rules"]["deny_if"]["amount_gt"] == "0.01"
    assert factory._completion_for("transfer_to_lp") == [{"type": "tx_count", "threshold": "1"}]


class _FakeWallet:
    def __init__(self, pact=None):
        self.pact = pact or {"status": "active", "api_key": "pact-key"}
        self.submit_calls = 0
        self.transfer_calls = 0

    async def get_pact(self, pact_id):
        return self.pact

    async def submit_pact(self, *args, **kwargs):
        self.submit_calls += 1
        return {"pact_id": "new-pact", "status": "pending_approval"}

    async def transfer_tokens(self, *args, **kwargs):
        self.transfer_calls += 1
        return {"status": "submitted", "transaction_hash": "0xabc"}


class _FakeWallets:
    def __init__(self, wallet):
        self.wallet = wallet
        self.lp_address = "0x00000000000000000000000000000000000000aa"
        self.yield_address = "0x00000000000000000000000000000000000000bb"

    def for_role(self, role):
        return self.wallet


@pytest.mark.asyncio
async def test_submit_yield_pact_reuses_active_transfer_pact(tmp_path):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    settings = ProtocolSettings(native_token_id="SETH")
    wallet = _FakeWallet({"status": "active", "api_key": "pact-key"})
    wallets = _FakeWallets(wallet)
    factory = AgentToolFactory(AppConfig(protocols=settings), db, EventBus(), wallets, AaveAdapter(settings), UniswapV3Adapter(settings))
    policy = factory._policies_for("yield_optimizer", "transfer_to_lp", "0.01")
    db.upsert_pact("yield_optimizer", "转账给 LP", "pending_approval", "intent", policy, factory._completion_for("transfer_to_lp"), external_pact_id="pact-1")

    result = json.loads(await factory.submit_yield_pact("转账给 LP", "intent", "plan", "transfer_to_lp", "0.01"))

    assert result["existing_pact"] is True
    assert result["active"] is True
    assert result["can_execute"] is True
    assert result["pact_id"] == "pact-1"
    assert result["pact_api_key"] == "pact-key"
    assert wallet.submit_calls == 0


@pytest.mark.asyncio
async def test_one_time_transfer_blocks_duplicate_pact_and_transfer(tmp_path):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    db.set_goal("转 1% 的 SETH 给 LP Manager，只转一次")
    settings = ProtocolSettings(native_token_id="SETH")
    wallet = _FakeWallet({"status": "active", "api_key": "pact-key"})
    wallets = _FakeWallets(wallet)
    factory = AgentToolFactory(AppConfig(protocols=settings), db, EventBus(), wallets, AaveAdapter(settings), UniswapV3Adapter(settings))
    db.record_transaction(
        "yield_optimizer",
        "existing-once",
        "pact-1",
        "SETH",
        "transfer",
        "submitted",
        {"token_id": "SETH", "destination": wallets.lp_address, "amount": "0.01"},
    )

    pact_result = json.loads(await factory.submit_yield_pact("转账给 LP", "intent", "plan", "transfer_to_lp", "0.01"))
    transfer_result = json.loads(await factory.transfer_from_yield("pact-1", "pact-key", "SETH", wallets.lp_address, "0.01"))

    assert pact_result["already_executed"] is True
    assert transfer_result["already_executed"] is True
    assert wallet.submit_calls == 0
    assert wallet.transfer_calls == 0


class _StatusByPactWallet(_FakeWallet):
    def __init__(self, statuses):
        super().__init__()
        self.statuses = statuses

    async def get_pact(self, pact_id):
        return self.statuses[pact_id]


@pytest.mark.asyncio
async def test_find_pact_prefers_active_over_newer_pending(tmp_path):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    settings = ProtocolSettings(native_token_id="SETH")
    wallet = _StatusByPactWallet({
        "pending-pact": {"status": "pending_approval"},
        "active-pact": {"status": "active", "api_key": "active-key"},
    })
    wallets = _FakeWallets(wallet)
    factory = AgentToolFactory(AppConfig(protocols=settings), db, EventBus(), wallets, AaveAdapter(settings), UniswapV3Adapter(settings))
    policy = factory._policies_for("yield_optimizer", "transfer_to_lp", "0.01")
    db.upsert_pact("yield_optimizer", "active", "active", "intent", policy, factory._completion_for("transfer_to_lp"), external_pact_id="active-pact")
    db.upsert_pact("yield_optimizer", "pending", "pending_approval", "intent", policy, factory._completion_for("transfer_to_lp"), external_pact_id="pending-pact")

    result = json.loads(await factory.find_yield_pact("transfer_to_lp", "0.01"))

    assert result["pact_id"] == "active-pact"
    assert result["can_execute"] is True
    assert result["pact_api_key"] == "active-key"
