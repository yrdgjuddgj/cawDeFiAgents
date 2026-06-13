from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from dataclasses import dataclass
from typing import Any

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from ..caw import contract_policy, request_id, time_completion, transfer_policy, tx_count_completion
from ..config import AppConfig
from ..db import Database
from ..defi.aave import AaveAdapter
from ..defi.abi import to_wei_decimal
from ..defi.uniswap import UniswapV3Adapter
from ..events import EventBus


class PactInput(BaseModel):
    name: str = Field(description="pact 名称")
    intent: str = Field(description="pact 的自然语言意图")
    execution_plan: str = Field(description="用户可读的执行计划，包含 Summary/Operations/Risk Controls")
    policy_kind: str = Field(description="transfer_to_lp | transfer_to_yield | aave_weth | uniswap")
    amount_limit: str = Field(default="1000000", description="转账 token 单笔上限，按 token 单位")


class PactLookupInput(BaseModel):
    policy_kind: str = Field(description="transfer_to_lp | transfer_to_yield | aave_weth | uniswap")
    amount_limit: str = Field(default="1000000", description="转账 token 单笔上限，按 token 单位")


class TransferInput(BaseModel):
    pact_id: str
    pact_api_key: str
    token_id: str
    destination: str
    amount: str
    description: str = ""


class ContractCallInput(BaseModel):
    pact_id: str
    pact_api_key: str
    contract_addr: str
    calldata: str
    description: str = ""
    value: str = "0"


class TaskInput(BaseModel):
    goal_version: int
    kind: str
    payload: dict[str, Any]


class AmountInput(BaseModel):
    amount: str = Field(description="十进制数量，例如 1.5")


class LPActionInput(BaseModel):
    action: str = Field(description="approve_usdc | approve_weth | mint | collect | decrease | burn | swap")
    pact_id: str = ""
    pact_api_key: str = ""
    amount0: str = "0"
    amount1: str = "0"
    token_id: int = 0
    liquidity: str = "0"
    lower_tick: int = 0
    upper_tick: int = 0


@dataclass
class AgentToolFactory:
    config: AppConfig
    db: Database
    events: EventBus
    wallets: Any
    aave: AaveAdapter
    uniswap: UniswapV3Adapter

    def yield_tools(self) -> list[StructuredTool]:
        return [
            StructuredTool.from_function(coroutine=self.query_yield_balances, name="query_yield_wallet_balances", description="查询 Yield Optimizer CAW 钱包余额。"),
            StructuredTool.from_function(coroutine=self.query_aave_apy, name="query_aave_weth_lending_apy", description="查询 Aave V3 Sepolia WETH/SETH lending APY。"),
            StructuredTool.from_function(coroutine=self.query_lp_apr, name="query_uniswap_lp_apr", description="查询 Uniswap V3 Sepolia LP fee APR。"),
            StructuredTool.from_function(coroutine=self.find_yield_pact, name="find_yield_caw_pact", description="查询并刷新 Yield Optimizer 已有 CAW pact；active 时返回 pact_id 和 pact_api_key，提交新 pact 前必须先调用。", args_schema=PactLookupInput),
            StructuredTool.from_function(coroutine=self.submit_yield_pact, name="submit_yield_caw_pact", description="为 Yield Optimizer 钱包提交 CAW pact；若已有 pending/active 同类 pact 会直接返回已有 pact，不重复提交。", args_schema=PactInput),
            StructuredTool.from_function(coroutine=self.transfer_from_yield, name="transfer_to_lp_manager", description="使用已批准 pact 从 Yield 钱包转账给 LP Manager。", args_schema=TransferInput),
            StructuredTool.from_function(coroutine=self.dispatch_lp_task, name="dispatch_lp_manager_task", description="向 LP Manager Agent 派发结构化任务。", args_schema=TaskInput),
            StructuredTool.from_function(coroutine=self.read_lp_reports, name="read_lp_manager_reports", description="读取 LP Manager 的执行报告。"),
            StructuredTool.from_function(coroutine=self.prepare_aave_deposit_eth, name="prepare_aave_weth_deposit_call", description="生成 Aave WETH Gateway depositETH 所需 calldata；调用时 value 必须等于存入的 SETH 数量。", args_schema=AmountInput),
            StructuredTool.from_function(coroutine=self.prepare_aave_withdraw_eth, name="prepare_aave_weth_withdraw_calls", description="生成 Aave WETH Gateway withdrawETH 所需 aWETH approve 和 withdrawETH calldata。", args_schema=AmountInput),
        ]

    def lp_tools(self) -> list[StructuredTool]:
        return [
            StructuredTool.from_function(coroutine=self.query_lp_balances, name="query_lp_wallet_balances", description="查询 LP Manager CAW 钱包余额。"),
            StructuredTool.from_function(coroutine=self.query_lp_apr, name="query_uniswap_lp_apr", description="查询 Uniswap V3 Sepolia LP fee APR。"),
            StructuredTool.from_function(coroutine=self.find_lp_pact, name="find_lp_caw_pact", description="查询并刷新 LP Manager 已有 CAW pact；active 时返回 pact_id 和 pact_api_key，提交新 pact 前必须先调用。", args_schema=PactLookupInput),
            StructuredTool.from_function(coroutine=self.submit_lp_pact, name="submit_lp_caw_pact", description="为 LP Manager 钱包提交 CAW pact；若已有 pending/active 同类 pact 会直接返回已有 pact，不重复提交。", args_schema=PactInput),
            StructuredTool.from_function(coroutine=self.lp_action, name="execute_lp_manager_action", description="执行 LP Manager 的 approve/mint/collect/decrease/burn/swap 链上动作。", args_schema=LPActionInput),
            StructuredTool.from_function(coroutine=self.return_funds_to_yield, name="return_funds_to_yield_optimizer", description="使用已批准 pact 把手续费或闲置资金返还 Yield Optimizer。", args_schema=TransferInput),
            StructuredTool.from_function(coroutine=self.complete_current_lp_task, name="complete_current_lp_task", description="完成当前 LP Manager 任务并写执行报告。", args_schema=TaskInput),
        ]

    async def query_yield_balances(self) -> str:
        return await self._json_result(self.wallets.yield_wallet.list_balances(force_refresh=True))

    async def query_lp_balances(self) -> str:
        return await self._json_result(self.wallets.lp_wallet.list_balances(force_refresh=True))

    async def query_aave_apy(self) -> str:
        snapshot = await self.aave.query_supply_apy()
        row = self.db.add_yield_snapshot("aave_v3_sepolia_weth", snapshot.apy_bps, snapshot.risk_bps, snapshot.details)
        await self.events.publish("yield_snapshot", row)
        return json.dumps(row, ensure_ascii=False)

    async def query_lp_apr(self) -> str:
        snapshot = await self.uniswap.query_lp_apr()
        row = self.db.add_yield_snapshot("uniswap_v3_sepolia_lp", snapshot.fee_apr_bps, snapshot.risk_bps, snapshot.details)
        await self.events.publish("yield_snapshot", row)
        return json.dumps(row, ensure_ascii=False)

    async def find_yield_pact(self, policy_kind: str, amount_limit: str = "1000000") -> str:
        result = await self._find_reusable_pact("yield_optimizer", policy_kind, amount_limit)
        return json.dumps(result or {"success": True, "found": False, "next_action": "没有可复用 pact，可以提交新的最小权限 pact"}, ensure_ascii=False)

    async def find_lp_pact(self, policy_kind: str, amount_limit: str = "1000000") -> str:
        result = await self._find_reusable_pact("lp_manager", policy_kind, amount_limit)
        return json.dumps(result or {"success": True, "found": False, "next_action": "没有可复用 pact，可以提交新的最小权限 pact"}, ensure_ascii=False)

    async def submit_yield_pact(self, name: str, intent: str, execution_plan: str, policy_kind: str, amount_limit: str = "1000000") -> str:
        return await self._submit_pact("yield_optimizer", name, intent, execution_plan, policy_kind, amount_limit)

    async def submit_lp_pact(self, name: str, intent: str, execution_plan: str, policy_kind: str, amount_limit: str = "1000000") -> str:
        return await self._submit_pact("lp_manager", name, intent, execution_plan, policy_kind, amount_limit)

    async def transfer_from_yield(self, pact_id: str, pact_api_key: str, token_id: str, destination: str, amount: str, description: str = "") -> str:
        return await self._transfer("yield_optimizer", pact_id, pact_api_key, token_id, destination, amount, description)

    async def return_funds_to_yield(self, pact_id: str, pact_api_key: str, token_id: str, destination: str, amount: str, description: str = "") -> str:
        return await self._transfer("lp_manager", pact_id, pact_api_key, token_id, destination, amount, description)

    async def dispatch_lp_task(self, goal_version: int, kind: str, payload: dict[str, Any]) -> str:
        task = self.db.create_task(goal_version, "yield_optimizer", "lp_manager", kind, payload)
        await self.events.publish("task_created", task)
        return json.dumps({"success": True, "task": task}, ensure_ascii=False)

    async def read_lp_reports(self) -> str:
        reports = [r for r in self.db.list_reports(20) if r["role"] == "lp_manager"]
        return json.dumps({"success": True, "reports": reports}, ensure_ascii=False)

    async def prepare_aave_deposit_eth(self, amount: str) -> str:
        raw = to_wei_decimal(amount, 18)
        address = self.wallets.yield_address
        calldata = self.aave.build_deposit_eth_calldata(address)
        return json.dumps(
            {
                "success": True,
                "calls": [
                    {
                        "contract": self.config.protocols.aave_weth_gateway,
                        "calldata": calldata,
                        "value": str(raw),
                        "description": "Deposit SETH through Aave WETH Gateway",
                    }
                ],
            },
            ensure_ascii=False,
        )

    async def prepare_aave_withdraw_eth(self, amount: str) -> str:
        raw = to_wei_decimal(amount, 18)
        address = self.wallets.yield_address
        approve = self.aave.build_approve_atoken_calldata(raw)
        withdraw = self.aave.build_withdraw_eth_calldata(raw, address)
        return json.dumps(
            {
                "success": True,
                "calls": [
                    {"contract": self.config.protocols.aave_weth_a_token, "calldata": approve, "value": "0", "description": "Approve Aave WETH Gateway to spend aWETH"},
                    {"contract": self.config.protocols.aave_weth_gateway, "calldata": withdraw, "value": "0", "description": "Withdraw SETH through Aave WETH Gateway"},
                ],
            },
            ensure_ascii=False,
        )

    async def lp_action(self, action: str, pact_id: str = "", pact_api_key: str = "", amount0: str = "0", amount1: str = "0", token_id: int = 0, liquidity: str = "0", lower_tick: int = 0, upper_tick: int = 0) -> str:
        calls = self._build_lp_calls(action, amount0, amount1, token_id, liquidity, lower_tick, upper_tick)
        if not pact_id or not pact_api_key:
            return json.dumps({"success": True, "prepared_only": True, "calls": calls, "next_action": "等待 LP Manager pact active 后再执行"}, ensure_ascii=False)
        results = []
        for call in calls:
            result = await self._contract_call("lp_manager", pact_id, pact_api_key, call["contract"], call["calldata"], call["description"])
            results.append(json.loads(result))
        return json.dumps({"success": True, "results": results}, ensure_ascii=False)

    async def complete_current_lp_task(self, goal_version: int, kind: str, payload: dict[str, Any]) -> str:
        task_id = int(payload.get("task_id", 0))
        title = payload.get("title", "LP Manager 执行报告")
        body = payload.get("body", "任务已处理")
        report = self.db.add_report("lp_manager", title, body, payload, task_id=task_id or None)
        if task_id:
            self.db.update_task(task_id, "completed", {"report_id": report["id"]})
        await self.events.publish("report_created", report)
        return json.dumps({"success": True, "report": report}, ensure_ascii=False)

    async def _submit_pact(self, role: str, name: str, intent: str, execution_plan: str, policy_kind: str, amount_limit: str) -> str:
        existing = await self._find_reusable_pact(role, policy_kind, amount_limit)
        if existing and existing.get("found"):
            existing["success"] = True
            existing["existing_pact"] = not existing.get("already_executed")
            return json.dumps(existing, ensure_ascii=False)

        policies = self._policies_for(role, policy_kind, amount_limit)
        completion = self._completion_for(policy_kind)
        wallet = self.wallets.for_role(role)
        local = self.db.upsert_pact(role, name, "submitting", intent, policies, completion)
        try:
            pact = await wallet.submit_pact(intent, execution_plan, policies, completion, name, original_intent=intent)
            pact_id = pact.get("pact_id") or pact.get("id") or pact.get("uuid") or ""
            status = pact.get("status", "pending_approval")
            api_key = pact.get("api_key", "")
            self.db.update_pact_status(pact_id, status, api_key)
            saved = self.db.upsert_pact(role, name, status, intent, policies, completion, external_pact_id=pact_id, api_key=api_key)
            await self.events.publish("pact_submitted", saved)
            return json.dumps({"success": True, "pact_id": pact_id, "status": status, "api_key": api_key, "local_pact": saved}, ensure_ascii=False)
        except Exception as exc:
            self.db.add_audit("error", role, "提交 CAW pact 失败", {"error": str(exc), "local_pact_id": local["id"]})
            return json.dumps({"success": False, "reason": str(exc), "next_action": "检查 CAW 钱包配置或在 Cobo App 中处理授权"}, ensure_ascii=False)

    async def _transfer(self, role: str, pact_id: str, pact_api_key: str, token_id: str, destination: str, amount: str, description: str) -> str:
        requested_destination = destination
        destination = self._resolve_destination(destination)
        transfer_kind = self._transfer_kind_for(role, destination)
        existing_tx = self._one_time_transfer_done(role, transfer_kind, amount) if transfer_kind else None
        if existing_tx:
            return json.dumps({"success": True, "already_executed": True, "transaction": existing_tx, "next_action": "当前目标已提交过一次性转账，不要再次转账或申请 pact"}, ensure_ascii=False)

        req = self._transfer_request_id(role, transfer_kind, token_id, destination, amount)
        wallet = self.wallets.for_role(role)
        source_address = self._source_address_for(role)
        payload = {"token_id": token_id, "source_address": source_address, "destination": destination, "amount": amount, "description": description}
        if requested_destination != destination:
            payload["requested_destination"] = requested_destination
        self.db.record_transaction(role, req, pact_id, self.config.protocols.chain_id, "transfer", "submitting", payload)
        try:
            result = await wallet.transfer_tokens(pact_api_key, pact_id, self.config.protocols.chain_id, token_id, destination, amount, req, src_addr=source_address, description=description)
            status = result.get("status") or result.get("status_display") or "submitted"
            row = self.db.record_transaction(role, req, pact_id, self.config.protocols.chain_id, "transfer", status, payload, result, result.get("transaction_hash", ""))
            await self.events.publish("transaction_submitted", row)
            return json.dumps({"success": True, "tx_request_id": req, "transaction": row}, ensure_ascii=False)
        except Exception as exc:
            row = self.db.record_transaction(role, req, pact_id, self.config.protocols.chain_id, "transfer", "failed", payload, {"error": str(exc)})
            await self.events.publish("transaction_failed", row)
            return json.dumps({"success": False, "reason": str(exc), "tx_request_id": req}, ensure_ascii=False)

    async def _contract_call(self, role: str, pact_id: str, pact_api_key: str, contract_addr: str, calldata: str, description: str, value: str = "0") -> str:
        req = request_id(f"{role}-call")
        wallet = self.wallets.for_role(role)
        payload = {"contract_addr": contract_addr, "calldata": calldata, "description": description, "value": value}
        self.db.record_transaction(role, req, pact_id, self.config.protocols.chain_id, "contract_call", "submitting", payload)
        try:
            result = await wallet.contract_call(pact_api_key, self.config.protocols.chain_id, contract_addr, calldata, req, value=value)
            status = result.get("status") or result.get("status_display") or "submitted"
            row = self.db.record_transaction(role, req, pact_id, self.config.protocols.chain_id, "contract_call", status, payload, result, result.get("transaction_hash", ""))
            await self.events.publish("transaction_submitted", row)
            return json.dumps({"success": True, "tx_request_id": req, "transaction": row}, ensure_ascii=False)
        except Exception as exc:
            row = self.db.record_transaction(role, req, pact_id, self.config.protocols.chain_id, "contract_call", "failed", payload, {"error": str(exc)})
            await self.events.publish("transaction_failed", row)
            return json.dumps({"success": False, "reason": str(exc), "tx_request_id": req}, ensure_ascii=False)

    async def _find_reusable_pact(self, role: str, policy_kind: str, amount_limit: str) -> dict[str, Any] | None:
        existing_tx = self._one_time_transfer_done(role, policy_kind, amount_limit)
        if existing_tx:
            return {
                "success": True,
                "found": True,
                "already_executed": True,
                "policy_kind": policy_kind,
                "transaction": existing_tx,
                "next_action": "当前目标已提交过一次性转账，不要再次申请 pact 或转账",
            }

        expected_names = {policy.get("name") for policy in self._policies_for(role, policy_kind, amount_limit)}
        wallet = self.wallets.for_role(role)
        fallback: dict[str, Any] | None = None
        for pact in self.db.list_pacts(200):
            if pact.get("role") != role or not pact.get("external_pact_id"):
                continue
            policies = pact.get("policies", [])
            names = {policy.get("name") for policy in policies}
            if not expected_names.intersection(names):
                continue
            if not self._pact_covers_transfer(role, policy_kind, amount_limit, policies):
                continue
            result = await self._refresh_reusable_pact(role, policy_kind, pact, wallet)
            if not result:
                continue
            if result.get("can_execute"):
                return result
            if result.get("active") and not fallback:
                fallback = result
            elif not fallback:
                fallback = result
        return fallback

    async def _refresh_reusable_pact(self, role: str, policy_kind: str, pact: dict[str, Any], wallet: Any) -> dict[str, Any] | None:
        status = str(pact.get("status") or "")
        api_key = ""
        try:
            remote = await wallet.get_pact(pact["external_pact_id"])
            status = str(remote.get("status") or remote.get("status_display") or status)
            api_key = str(remote.get("api_key") or "")
            self.db.update_pact_status(pact["external_pact_id"], status, api_key)
        except Exception:
            api_key = self.db.get_pact_api_key(pact["external_pact_id"])
        normalized = self._normalized_status(status)
        if normalized in {"completed", "expired", "revoked", "rejected", "denied"}:
            return None
        active = normalized == "active"
        if active and not api_key:
            api_key = self.db.get_pact_api_key(pact["external_pact_id"])
        can_execute = active and bool(api_key)
        if active and not api_key:
            next_action = "pact 已同意但本地暂未拿到 pact_api_key，请下一轮刷新 pact；不要重复提交 pact"
        elif active:
            next_action = "pact 已同意，使用 pact_id 和 pact_api_key 直接执行交易"
        else:
            next_action = "pact 正在等待用户批准，不要重复提交 pact"
        return {
            "success": True,
            "found": True,
            "policy_kind": policy_kind,
            "pact_id": pact["external_pact_id"],
            "status": status,
            "active": active,
            "can_execute": can_execute,
            "api_key": api_key if active else "",
            "pact_api_key": api_key if active else "",
            "next_action": next_action,
        }

    def _resolve_destination(self, destination: str) -> str:
        normalized = str(destination or "").strip().lower().replace("-", "_")
        if normalized in {"lp_manager", "lp manager", "lp_manager_agent", "lp manager agent"}:
            return self.wallets.lp_address
        if normalized in {"yield_optimizer", "yield optimizer", "yield_optimizer_agent", "yield optimizer agent"}:
            return self.wallets.yield_address
        return str(destination or "").strip()

    def _transfer_kind_for(self, role: str, destination: str) -> str:
        normalized = str(destination or "").lower()
        if role == "yield_optimizer" and normalized == str(self.wallets.lp_address).lower():
            return "transfer_to_lp"
        if role == "lp_manager" and normalized == str(self.wallets.yield_address).lower():
            return "transfer_to_yield"
        return ""

    def _source_address_for(self, role: str) -> str:
        if role == "yield_optimizer":
            return self.wallets.yield_address
        if role == "lp_manager":
            return self.wallets.lp_address
        return ""

    def _pact_covers_transfer(self, role: str, policy_kind: str, amount: str, policies: list[dict[str, Any]]) -> bool:
        if policy_kind not in {"transfer_to_lp", "transfer_to_yield"}:
            return True
        expected_destination = self.wallets.lp_address if policy_kind == "transfer_to_lp" else self.wallets.yield_address
        expected_token = self.config.protocols.native_token_id.upper()
        requested_amount = self._decimal_or_none(amount)
        for policy in policies:
            rules = policy.get("rules") or {}
            when = rules.get("when") or {}
            token_allowed = any(str(item.get("token_id") or "").upper() == expected_token for item in when.get("token_in", []))
            destination_allowed = any(str(item.get("address") or "").lower() == str(expected_destination).lower() for item in when.get("destination_address_in", []))
            limit = self._decimal_or_none((rules.get("deny_if") or {}).get("amount_gt"))
            if token_allowed and destination_allowed and requested_amount is not None and limit is not None and requested_amount <= limit:
                return True
        return False

    @staticmethod
    def _decimal_or_none(value: Any) -> Decimal | None:
        try:
            return Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None

    def _one_time_transfer_done(self, role: str, policy_kind: str, amount_limit: str) -> dict[str, Any] | None:
        if policy_kind not in {"transfer_to_lp", "transfer_to_yield"}:
            return None
        goal = self.db.get_goal()
        if not goal or not self._goal_requests_single_transfer(str(goal.get("message") or "")):
            return None
        destination = self.wallets.lp_address if policy_kind == "transfer_to_lp" else self.wallets.yield_address
        for tx in self.db.list_transactions(200):
            if tx.get("role") != role or tx.get("operation") != "transfer":
                continue
            if str(tx.get("created_at") or "") < str(goal.get("updated_at") or ""):
                continue
            status = self._normalized_status(tx.get("status"))
            if status in {"failed", "rejected", "cancelled", "canceled", "error"}:
                continue
            payload = tx.get("payload") or {}
            if str(payload.get("token_id") or "").upper() != self.config.protocols.native_token_id.upper():
                continue
            if str(payload.get("destination") or "").lower() != str(destination).lower():
                continue
            if amount_limit and str(payload.get("amount") or "") != str(amount_limit):
                continue
            return tx
        return None

    def _transfer_request_id(self, role: str, policy_kind: str, token_id: str, destination: str, amount: str) -> str:
        goal = self.db.get_goal()
        if policy_kind and goal and self._goal_requests_single_transfer(str(goal.get("message") or "")):
            digest = hashlib.sha256(f"{role}|{goal['version']}|{policy_kind}|{token_id}|{destination.lower()}|{amount}".encode()).hexdigest()[:20]
            return f"{role[:5]}-once-{digest}"
        return request_id(f"{role}-transfer")

    @staticmethod
    def _goal_requests_single_transfer(message: str) -> bool:
        return bool(re.search(r"只转一次|仅转一次|一次性|一次|one[- ]?time|only once|single", message, re.I))

    @staticmethod
    def _normalized_status(status: Any) -> str:
        return re.sub(r"[^a-z0-9]+", "_", str(status or "").lower()).strip("_")

    def _policies_for(self, role: str, policy_kind: str, amount_limit: str) -> list[dict[str, Any]]:
        chain = self.config.protocols.chain_id
        if policy_kind == "transfer_to_lp":
            return [transfer_policy("yield-to-lp-seth", chain, self.config.protocols.native_token_id, self.wallets.lp_address, amount_limit)]
        if policy_kind == "transfer_to_yield":
            return [transfer_policy("lp-to-yield-seth", chain, self.config.protocols.native_token_id, self.wallets.yield_address, amount_limit)]
        if policy_kind in {"aave", "aave_weth"}:
            return [contract_policy("aave-weth-sepolia-contracts", chain, [self.config.protocols.aave_weth_gateway, self.config.protocols.aave_weth_address, self.config.protocols.aave_weth_a_token, self.config.protocols.aave_pool, self.config.protocols.aave_data_provider])]
        if policy_kind == "uniswap":
            return [contract_policy("uniswap-v3-sepolia-contracts", chain, self.config.protocols.allowed_contracts)]
        return [contract_policy(f"{role}-configured-contracts", chain, self.config.protocols.allowed_contracts)]

    def _completion_for(self, policy_kind: str) -> list[dict[str, str]]:
        if policy_kind in {"transfer_to_lp", "transfer_to_yield"}:
            return tx_count_completion(1)
        return time_completion(24)

    def _build_lp_calls(self, action: str, amount0: str, amount1: str, token_id: int, liquidity: str, lower_tick: int, upper_tick: int) -> list[dict[str, str]]:
        p = self.config.protocols
        recipient = self.wallets.lp_address
        if action == "approve_usdc":
            raw = to_wei_decimal(amount0 or amount1 or "0", 6)
            return [{"contract": p.caw_usdc_address, "calldata": self.uniswap.build_approve_calldata(p.uniswap_position_manager, raw), "description": "Approve USDC to Uniswap position manager"}]
        if action == "approve_weth":
            raw = to_wei_decimal(amount0 or amount1 or "0", 18)
            return [{"contract": p.weth_address, "calldata": self.uniswap.build_approve_calldata(p.uniswap_position_manager, raw), "description": "Approve WETH to Uniswap position manager"}]
        if action == "mint":
            amount0_raw = to_wei_decimal(amount0, 6)
            amount1_raw = to_wei_decimal(amount1, 18)
            calldata = self.uniswap.build_mint_calldata(p.caw_usdc_address, p.weth_address, lower_tick, upper_tick, amount0_raw, amount1_raw, recipient)
            return [{"contract": p.uniswap_position_manager, "calldata": calldata, "description": "Mint Uniswap V3 LP position"}]
        if action == "collect":
            return [{"contract": p.uniswap_position_manager, "calldata": self.uniswap.build_collect_calldata(token_id, recipient), "description": "Collect Uniswap V3 fees"}]
        if action == "decrease":
            return [{"contract": p.uniswap_position_manager, "calldata": self.uniswap.build_decrease_liquidity_calldata(token_id, int(liquidity)), "description": "Decrease Uniswap V3 liquidity"}]
        if action == "burn":
            return [{"contract": p.uniswap_position_manager, "calldata": self.uniswap.build_burn_calldata(token_id), "description": "Burn empty Uniswap V3 NFT position"}]
        if action == "swap":
            raw = to_wei_decimal(amount0, 6)
            calldata = self.uniswap.build_swap_exact_input_single_calldata(p.caw_usdc_address, p.weth_address, recipient, raw, 0)
            return [{"contract": p.uniswap_swap_router, "calldata": calldata, "description": "Swap USDC to WETH for LP ratio"}]
        return [{"contract": "", "calldata": "", "description": f"未知 LP action: {action}"}]

    async def _json_result(self, awaitable: Any) -> str:
        try:
            result = await awaitable
            return json.dumps({"success": True, "result": result}, ensure_ascii=False, default=str)
        except Exception as exc:
            return json.dumps({"success": False, "reason": str(exc)}, ensure_ascii=False)

