import asyncio
import pytest

from backend.app.agents.runtime import AgentRuntime, YIELD_SYSTEM_PROMPT
from backend.app.caw import WalletRegistry, seth_balance_summary
from backend.app.config import AppConfig, ProtocolSettings, WalletSettings
from types import SimpleNamespace

from backend.app.db import Database
from backend.app.events import EventBus


@pytest.mark.asyncio
async def test_wallet_registry_rejects_same_wallet_id():
    settings = WalletSettings("yield_optimizer", "https://api.agenticwallet.cobo.com", "key", "same")
    registry = WalletRegistry.from_settings(settings, WalletSettings("lp_manager", "https://api.agenticwallet.cobo.com", "key2", "same"), ProtocolSettings())
    result = await registry.verify()
    assert result["ready"] is False
    assert "两个不同" in result["reason"]


def test_yield_prompt_forbids_strategy_questions():
    assert "不要向用户反问策略选择" in YIELD_SYSTEM_PROMPT
    assert "持有，持续观察" in YIELD_SYSTEM_PROMPT


def test_seth_balance_summary_reads_caw_balance_items():
    raw = {
        "data": [
            {"chain_id": "SETH", "token_id": "SETH", "amount": "0.125000", "total": "0.125000"},
            {"chain_id": "SETH", "token_id": "SETH_USDC", "amount": "10"},
            {"chain_id": "SETH", "token_id": "SETH", "amount": "0.375"},
        ]
    }

    summary = seth_balance_summary(raw, "SETH")

    assert summary["amount"] == "0.5"
    assert len(summary["balances"]) == 2


@pytest.mark.asyncio
async def test_goal_update_wakes_yield_optimizer_immediately(tmp_path, monkeypatch):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    runtime = AgentRuntime(
        config=AppConfig(database_path=tmp_path / "agent.sqlite3", loop_interval_seconds=60, strategy_review_interval_seconds=3600),
        db=db,
        events=EventBus(),
        tools=SimpleNamespace(wallets=SimpleNamespace(yield_address="0xYield", lp_address="0xLp")),
        readiness={"ready": True},
    )
    called = asyncio.Event()

    async def fake_run_yield_turn(goal):
        assert goal["message"] == "立即调整策略"
        called.set()

    monkeypatch.setattr(runtime, "_run_yield_turn", fake_run_yield_turn)
    monkeypatch.setattr(runtime, "_run_lp_task_if_any", lambda: asyncio.sleep(0))

    runtime._worker = asyncio.create_task(runtime._loop())
    await asyncio.sleep(0.01)
    await runtime.set_goal("立即调整策略")

    try:
        await asyncio.wait_for(called.wait(), timeout=0.5)
    finally:
        await runtime.stop()
