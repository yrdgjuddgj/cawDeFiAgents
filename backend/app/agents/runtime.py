from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any

from langchain.agents import create_agent

from ..config import AppConfig
from ..db import Database
from ..events import EventBus
from .tools import AgentToolFactory


YIELD_SYSTEM_PROMPT = """你是 Yield Optimizer Agent，全局资金管理者。
你必须使用工具获取真实状态，不要编造余额、pact、交易或收益。
你的职责：
1. 查询 Yield 钱包余额。
2. 查询 Aave WETH/SETH lending APY 和 Uniswap LP APR。
3. 计算风险调整收益并决定现金、Aave WETH lending、LP Manager 分配。
4. 需要链上动作时，必须先调用 find_yield_caw_pact 查询同类 CAW pact；如果已有 active pact，必须使用返回的 pact_id 和 pact_api_key 直接执行交易，不得再次 submit pact。
5. 如果同类 pact 仍在 pending_approval/submitting，等待用户批准，不得重复提交相同 pact。
6. 如果用户目标包含“只转一次/一次性/only once”，当前目标版本已有转账提交记录后，不得再次转账或申请新 pact。
7. 你不能直接管理 Uniswap V3 NFT LP 头寸，只能给 LP Manager 派任务。
8. 用户目标会持续生效，直到下一个目标版本替换。
9. 你是自主 Agent，不要向用户反问策略选择、是否继续监控、是否等待资金增加；除 CAW pact 审批或缺少必须配置外，你必须自己选择 hold、monitor、rebalance、dispatch task 或 submit pact。
10. 如果当前资金太少、收益源不可用或风险调整收益不达标，你应记录“本轮决策：保持现状持有，持续观察新数据。”。
输出必须简洁，用一句话描述本次决策，不能输出表格，并通过工具记录关键任务和报告。"""


LP_SYSTEM_PROMPT = """你是 LP Manager Agent，专业 LP 仓位执行者。
你服从 Yield Optimizer 的策略目标，但 LP 的具体 tick、range、collect、reposition、退出细节由你自主决定。
你必须使用工具获取真实状态，不要编造 pact、交易或头寸。
需要链上动作时必须先调用 find_lp_caw_pact 查询同类 CAW pact；如果已有 active pact，必须使用返回的 pact_id 和 pact_api_key 直接执行交易，不得再次 submit pact。
如果同类 pact 仍在 pending_approval/submitting，等待用户批准，不得重复提交相同 pact。
每个任务结束时必须写执行报告。"""


@dataclass
class AgentRuntime:
    config: AppConfig
    db: Database
    events: EventBus
    tools: AgentToolFactory
    readiness: dict[str, Any] = field(default_factory=dict)
    balance_cache: dict[str, Any] = field(default_factory=dict)
    _balance_refresh: asyncio.Task | None = None
    _worker: asyncio.Task | None = None
    _stop: asyncio.Event = field(default_factory=asyncio.Event)
    _wake: asyncio.Event = field(default_factory=asyncio.Event)

    async def start(self) -> None:
        self.db.init()
        try:
            self.readiness = await asyncio.wait_for(self.tools.wallets.verify(), timeout=self.config.caw_verify_timeout_seconds)
        except TimeoutError:
            self.readiness = {
                "ready": False,
                "reason": f"CAW 钱包校验超过 {self.config.caw_verify_timeout_seconds} 秒，请检查 API_URL/API_KEY/WALLET_ID、网络或 CAW 服务状态。",
                "wallets": {},
            }
        if not self.readiness.get("ready"):
            reason = self.readiness.get("reason", "未知 CAW 钱包配置错误")
            self.db.set_agent_state("yield_optimizer", "blocked", summary="等待真实 CAW 钱包", last_error=reason)
            self.db.set_agent_state("lp_manager", "blocked", summary="等待真实 CAW 钱包", last_error=reason)
            self.db.add_audit("warning", "system", "运行被阻塞：必须配置两个真实 Cobo Agentic Wallet。", self.readiness)
            await self.events.publish("runtime_blocked", {"reason": reason, "readiness": self.readiness})
        else:
            self.db.set_agent_state("yield_optimizer", "idle", wallet_id=self.config.yield_wallet.wallet_id, address=self.tools.wallets.yield_address, summary="等待用户目标")
            self.db.set_agent_state("lp_manager", "idle", wallet_id=self.config.lp_wallet.wallet_id, address=self.tools.wallets.lp_address, summary="等待 LP 任务")
            self.balance_cache = self._balances_from_readiness()
            self.db.add_audit("info", "system", "CAW 钱包门禁校验通过：已识别两个真实 Cobo Agentic Wallet。", self.readiness)
            await self.events.publish("runtime_ready", self.readiness)
        self._worker = asyncio.create_task(self._loop(), name="agent-runtime-loop")

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._worker:
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass

    async def set_goal(self, message: str) -> dict[str, Any]:
        goal = self.db.set_goal(message)
        self.db.add_audit("info", "user", "用户更新持续运行目标", goal)
        await self.events.publish("goal_updated", goal)
        # 用户更新目标后立即唤醒后台循环，避免等待下一次定时巡检。
        self.wake()
        return goal

    def wake(self) -> None:
        # 外部状态变化（例如 pact 被批准）后唤醒 Agent 尽快处理。
        self._wake.set()

    def cached_seth_balances(self) -> dict[str, Any]:
        # 前端快速读取缓存；真实 CAW 余额刷新在后台执行，避免页面等待钱包接口。
        if not self.balance_cache:
            self.balance_cache = self._balances_from_readiness()
        self.refresh_seth_balances_background()
        return self.balance_cache

    def refresh_seth_balances_background(self) -> None:
        if self._balance_refresh and not self._balance_refresh.done():
            return
        self._balance_refresh = asyncio.create_task(self._refresh_seth_balances(), name="agent-balance-refresh")

    async def _refresh_seth_balances(self) -> None:
        try:
            balances = await asyncio.wait_for(self.tools.wallets.seth_balances(force_refresh=True), timeout=12)
            for item in balances.values():
                item.setdefault("refreshing", False)
            self.balance_cache = balances
            await self.events.publish("agent_balances_refreshed", {"balances": balances})
        except Exception as exc:
            if not self.balance_cache:
                self.balance_cache = self._balances_from_readiness()
            for item in self.balance_cache.values():
                item["refreshing"] = True
                item["stale"] = True
                item["reason"] = str(exc)

    def _balances_from_readiness(self) -> dict[str, Any]:
        from ..caw import seth_balance_summary

        balances: dict[str, Any] = {}
        for role, wallet in (self.readiness.get("wallets") or {}).items():
            summary = seth_balance_summary(wallet.get("balances"), self.config.protocols.native_token_id)
            balances[role] = {"success": True, "refreshing": True, "stale": True, **summary}
        return balances

    def status(self) -> dict[str, Any]:
        return {
            "ready": bool(self.readiness.get("ready")),
            "readiness": self.readiness,
            "goal": self.db.get_goal(),
            "agents": self.db.list_agent_states(),
            "wallet_gate_message": None
            if self.readiness.get("ready")
            else "必须配置两个真实 Cobo Agentic Wallet。",
        }

    async def _loop(self) -> None:
        last_goal_version = 0
        last_strategy_review_at = 0.0
        while not self._stop.is_set():
            # 消耗进入本轮的唤醒信号；本轮运行期间的新目标会在本轮结束后继续触发下一轮。
            self._wake.clear()
            try:
                if not self.readiness.get("ready"):
                    await self._wait_for_next_tick(min(self.config.loop_interval_seconds, 15))
                    continue
                goal = self.db.get_goal()
                now = time.monotonic()
                if goal:
                    goal_version = int(goal["version"])
                    due_for_review = now - last_strategy_review_at >= self.config.strategy_review_interval_seconds
                    if goal_version != last_goal_version or due_for_review:
                        last_goal_version = goal_version
                        last_strategy_review_at = now
                        await self._run_yield_turn(goal)
                await self._run_lp_task_if_any()
            except Exception as exc:
                error = str(exc)
                self.db.add_audit("error", "runtime", "Agent runtime loop 异常", {"error": error})
                self.db.set_agent_state("yield_optimizer", "idle", wallet_id=self.config.yield_wallet.wallet_id, address=self.tools.wallets.yield_address, summary="本轮巡检失败，等待下一次自动巡检", last_error=error)
                await self.events.publish("runtime_error", {"error": error})
            await self._wait_for_next_tick(self.config.loop_interval_seconds)

    async def _wait_for_next_tick(self, timeout_seconds: float) -> None:
        if self._stop.is_set():
            return
        if self._wake.is_set():
            self._wake.clear()
            return
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=timeout_seconds)
            self._wake.clear()
        except TimeoutError:
            return

    async def _run_yield_turn(self, goal: dict[str, Any]) -> None:
        self.db.set_agent_state("yield_optimizer", "running", wallet_id=self.config.yield_wallet.wallet_id, address=self.tools.wallets.yield_address, summary="处理目标")
        if not self.config.llm_configured:
            await self._heuristic_yield_turn(goal)
            return
        executor = self._build_agent(YIELD_SYSTEM_PROMPT, self.tools.yield_tools())
        user_input = (
            f"当前持续目标版本: {goal['version']}\n"
            f"用户目标: {goal['message']}\n"
            "请查询收益和余额，决定是否派发 LP 任务或请求 CAW pact。"
        )
        try:
            output = await asyncio.wait_for(executor.ainvoke({"messages": [{"role": "user", "content": user_input}]}), timeout=self.config.llm_turn_timeout_seconds)
            text = self._agent_text(output)
            report = self.db.add_report("yield_optimizer", "Yield Optimizer 决策", text, {"goal": goal, "raw": repr(output)})
            await self.events.publish("report_created", report)
        except TimeoutError:
            text = f"本轮 LLM 决策超过 {self.config.llm_turn_timeout_seconds} 秒，已自动跳过并等待下一次巡检；不会要求用户继续对话。"
            report = self.db.add_report("yield_optimizer", "Yield Optimizer 决策超时", text, {"goal": goal, "timeout_seconds": self.config.llm_turn_timeout_seconds})
            await self.events.publish("report_created", report)
        self.db.set_agent_state("yield_optimizer", "idle", wallet_id=self.config.yield_wallet.wallet_id, address=self.tools.wallets.yield_address, summary="已完成本轮自主巡检，等待下一次自动巡检")
        await self.events.publish("agent_turn_completed", {"role": "yield_optimizer", "goal_version": goal["version"], "output": text})

    async def _heuristic_yield_turn(self, goal: dict[str, Any]) -> None:
        aave = await self.tools.aave.query_supply_apy()
        lp = await self.tools.uniswap.query_lp_apr()
        self.db.add_yield_snapshot("aave_v3_sepolia_weth", aave.apy_bps, aave.risk_bps, aave.details)
        self.db.add_yield_snapshot("uniswap_v3_sepolia_lp", lp.fee_apr_bps, lp.risk_bps, lp.details)
        allocation = "lp_manager" if lp.adjusted_apy_bps >= aave.adjusted_apy_bps else "aave"
        existing_lp_task = self._has_open_task(int(goal["version"]), "lp_manager", "manage_lp_position")
        task = None
        if allocation == "lp_manager" and not existing_lp_task:
            task = self.db.create_task(
                int(goal["version"]),
                "yield_optimizer",
                "lp_manager",
                "manage_lp_position",
                {
                    "goal": goal["message"],
                    "allocation_signal": allocation,
                    "lp_adjusted_apy_bps": lp.adjusted_apy_bps,
                    "aave_adjusted_apy_bps": aave.adjusted_apy_bps,
                    "instruction": "若 LP 风险调整收益占优，请准备 LP 建仓或维护计划；否则只报告不建仓。",
                },
            )
            await self.events.publish("task_created", task)
        if task:
            body = f"LLM 未配置，使用启发式策略。本轮自主决策：LP adjusted={lp.adjusted_apy_bps} bps，Aave adjusted={aave.adjusted_apy_bps} bps，已派发 LP Manager 任务；后续将按间隔持续观察。"
        else:
            body = f"LLM 未配置，使用启发式策略。本轮自主决策：持有并持续观察。LP adjusted={lp.adjusted_apy_bps} bps，Aave adjusted={aave.adjusted_apy_bps} bps，未发现需要新增派发的任务。"
        report = self.db.add_report("yield_optimizer", "Yield Optimizer 启发式决策", body, {"goal": goal, "task_id": task["id"] if task else None})
        await self.events.publish("report_created", report)
        self.db.set_agent_state("yield_optimizer", "idle", wallet_id=self.config.yield_wallet.wallet_id, address=self.tools.wallets.yield_address, summary="已完成本轮决策，等待下一次决策")

    def _has_open_task(self, goal_version: int, receiver: str, kind: str) -> bool:
        return any(
            task["goal_version"] == goal_version and task["receiver"] == receiver and task["kind"] == kind and task["status"] in {"created", "accepted", "running", "waiting_pact", "submitted_tx"}
            for task in self.db.list_tasks()
        )

    async def _run_lp_task_if_any(self) -> None:
        task = self.db.next_task_for("lp_manager")
        if not task:
            return
        self.db.update_task(task["id"], "running")
        self.db.set_agent_state("lp_manager", "running", wallet_id=self.config.lp_wallet.wallet_id, address=self.tools.wallets.lp_address, summary=f"处理任务 #{task['id']}")
        if not self.config.llm_configured:
            self.db.update_task(task["id"], "completed", {"mode": "heuristic", "message": "LLM 未配置，仅记录任务并等待人工配置 pact/执行"})
            report = self.db.add_report(
                "lp_manager",
                f"LP Manager 任务 #{task['id']} 启发式报告",
                "LLM 未配置，未自主提交 CAW pact 或链上交易；真实执行需要配置 LLM 与两个 CAW 钱包。",
                {"task": task},
                task_id=task["id"],
            )
            await self.events.publish("report_created", report)
            self.db.set_agent_state("lp_manager", "idle", wallet_id=self.config.lp_wallet.wallet_id, address=self.tools.wallets.lp_address, summary="等待下一项 LP 任务")
            return
        executor = self._build_agent(LP_SYSTEM_PROMPT, self.tools.lp_tools())
        try:
            output = await asyncio.wait_for(executor.ainvoke({"messages": [{"role": "user", "content": f"请处理 LP 任务：{json.dumps(task, ensure_ascii=False)}"}]}), timeout=self.config.llm_turn_timeout_seconds)
            text = self._agent_text(output)
            self.db.update_task(task["id"], "completed", {"raw": repr(output)})
            report = self.db.add_report("lp_manager", f"LP Manager 任务 #{task['id']} 报告", text, {"task": task, "raw": repr(output)}, task_id=task["id"])
        except TimeoutError:
            text = f"LP Manager LLM 处理超过 {self.config.llm_turn_timeout_seconds} 秒，任务保留为 created，等待下一次自动处理。"
            self.db.update_task(task["id"], "created", {"timeout_seconds": self.config.llm_turn_timeout_seconds})
            report = self.db.add_report("lp_manager", f"LP Manager 任务 #{task['id']} 超时", text, {"task": task, "timeout_seconds": self.config.llm_turn_timeout_seconds}, task_id=task["id"])
        await self.events.publish("report_created", report)
        self.db.set_agent_state("lp_manager", "idle", wallet_id=self.config.lp_wallet.wallet_id, address=self.tools.wallets.lp_address, summary="等待下一项 LP 任务")

    def _build_agent(self, system_prompt: str, tools: list[Any]) -> Any:
        try:
            from langchain_openai import ChatOpenAI
        except Exception as exc:
            raise RuntimeError("缺少 langchain-openai 依赖，无法创建 LLM Agent") from exc
        llm = ChatOpenAI(
            model=self.config.llm_model,
            api_key=self.config.llm_api_key,
            base_url=self.config.llm_base_url or None,
            temperature=self.config.llm_temperature,
        )
        return create_agent(model=llm, tools=tools, system_prompt=system_prompt, debug=False)

    def _agent_text(self, output: dict[str, Any]) -> str:
        messages = output.get("messages") if isinstance(output, dict) else None
        if messages:
            last = messages[-1]
            content = getattr(last, "content", None) or (last.get("content") if isinstance(last, dict) else None)
            if isinstance(content, list):
                return "\n".join(str(item.get("text", item)) if isinstance(item, dict) else str(item) for item in content)
            return str(content or last)
        return str(output)

