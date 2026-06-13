from __future__ import annotations

import asyncio
import inspect
import uuid
from decimal import Decimal, InvalidOperation
from dataclasses import dataclass
from typing import Any

from .config import ProtocolSettings, WalletSettings


TERMINAL_PACT_STATES = {"rejected", "expired", "revoked", "completed"}
SUCCESS_TX_STATES = {"Completed", "Success"}
FAILED_TX_STATES = {"Failed", "Rejected", "Cancelled"}


def request_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:24]}"


def transfer_policy(name: str, chain_id: str, token_id: str, destination: str, amount_gt: str) -> dict[str, Any]:
    return {
        "name": name,
        "type": "transfer",
        "rules": {
            "effect": "allow",
            "when": {
                "chain_in": [chain_id],
                "token_in": [{"chain_id": chain_id, "token_id": token_id}],
                "destination_address_in": [{"chain_id": chain_id, "address": destination}],
            },
            "deny_if": {"amount_gt": amount_gt},
        },
    }


def contract_policy(name: str, chain_id: str, contract_addresses: list[str], tx_count_gt: int = 20) -> dict[str, Any]:
    return {
        "name": name,
        "type": "contract_call",
        "rules": {
            "effect": "allow",
            "when": {
                "chain_in": [chain_id],
                "target_in": [{"chain_id": chain_id, "contract_addr": addr} for addr in sorted({a.lower() for a in contract_addresses})],
            },
            "deny_if": {"usage_limits": {"rolling_24h": {"tx_count_gt": tx_count_gt}}},
        },
    }


def time_completion(hours: int = 24) -> list[dict[str, str]]:
    return [{"type": "time_elapsed", "threshold": str(hours * 3600)}]


def tx_count_completion(count: int = 1) -> list[dict[str, str]]:
    return [{"type": "tx_count", "threshold": str(count)}]


def _as_dict(value: Any) -> dict[str, Any]:
    # CAW SDK 可能返回 dict，也可能返回 pydantic model；这里统一成 dict 读取。
    if isinstance(value, dict):
        return value
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", exclude_none=True)
    return {}


def _balance_items(raw: Any) -> list[dict[str, Any]]:
    # 兼容 list、data/result/items 嵌套以及 SDK model 返回。
    if raw is None:
        return []
    if isinstance(raw, list):
        return [_as_dict(item) for item in raw]
    data = _as_dict(raw)
    for key in ("result", "data", "items", "balances"):
        value = data.get(key)
        if isinstance(value, list):
            return [_as_dict(item) for item in value]
        if value is not None and value is not data:
            nested = _balance_items(value)
            if nested:
                return nested
    return [data] if data.get("token_id") else []


def _decimal_string(value: Any) -> str:
    try:
        amount = Decimal(str(value or "0"))
    except (InvalidOperation, ValueError):
        amount = Decimal("0")
    normalized = format(amount.normalize(), "f")
    return "0" if normalized == "-0" else normalized


def seth_balance_summary(raw: Any, token_id: str = "SETH") -> dict[str, Any]:
    # 只统计 CAW 返回的 SETH 可支配余额，不用虚拟余额或估算值。
    items = _balance_items(raw)
    total = Decimal("0")
    matched: list[dict[str, Any]] = []
    for item in items:
        if str(item.get("token_id") or item.get("tokenId") or "").upper() != token_id.upper():
            continue
        amount = _decimal_string(item.get("amount", item.get("total", "0")))
        total += Decimal(amount)
        matched.append({
            "chain_id": item.get("chain_id") or item.get("chainId") or "",
            "token_id": item.get("token_id") or item.get("tokenId") or token_id,
            "amount": amount,
            "total": _decimal_string(item.get("total", amount)),
            "updated_at": str(item.get("balance_updated_at") or item.get("updated_at") or ""),
        })
    return {"token_id": token_id, "amount": _decimal_string(total), "balances": matched}


@dataclass
class WalletGateResult:
    ready: bool
    reason: str
    addresses: dict[str, str]
    balances: dict[str, Any]


class CAWImportError(RuntimeError):
    pass


def _load_client_class():
    try:
        from cobo_agentic_wallet.client import WalletAPIClient
    except Exception as exc:  # pragma: no cover - 依赖缺失时由启动门禁提示
        raise CAWImportError(f"无法导入 cobo-agentic-wallet SDK: {exc}") from exc
    return WalletAPIClient


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def _call_first(obj: Any, names: list[str], *args: Any, **kwargs: Any) -> Any:
    last_error: Exception | None = None
    for name in names:
        fn = getattr(obj, name, None)
        if not fn:
            continue
        try:
            return await _maybe_await(fn(*args, **kwargs))
        except TypeError as exc:
            last_error = exc
            continue
    if last_error:
        raise last_error
    raise AttributeError(f"CAW SDK 不存在这些方法: {', '.join(names)}")


class CAWWallet:
    def __init__(self, settings: WalletSettings):
        self.settings = settings

    async def verify(self, chain_id: str) -> WalletGateResult:
        if not self.settings.configured:
            return WalletGateResult(False, f"{self.settings.role} 缺少真实 CAW 钱包配置", {}, {})
        WalletAPIClient = _load_client_class()
        async with WalletAPIClient(base_url=self.settings.api_url, api_key=self.settings.api_key) as client:
            addresses_raw = await self._list_addresses(client)
            balances_raw = await self._list_balances(client, force_refresh=True)
        address_map = self._address_map(addresses_raw)
        # 有些 CAW SDK 版本的地址列表接口返回为空，但余额接口会带 chain_id/address。
        # 这里用余额结果兜底识别真实链上地址，仍然不创建或模拟任何钱包。
        if chain_id not in address_map:
            address_map.update(self._address_map(balances_raw))
        if chain_id not in address_map:
            return WalletGateResult(False, f"{self.settings.role} 钱包没有 {chain_id} 地址，请先用 caw address create --chain-id {chain_id}", address_map, balances_raw)
        return WalletGateResult(True, "ready", address_map, balances_raw)

    async def submit_pact(
        self,
        intent: str,
        execution_plan: str,
        policies: list[dict[str, Any]],
        completion_conditions: list[dict[str, Any]],
        name: str,
        original_intent: str = "",
    ) -> dict[str, Any]:
        spec = {
            "policies": policies,
            "completion_conditions": completion_conditions,
            "execution_plan": execution_plan,
        }
        WalletAPIClient = _load_client_class()
        async with WalletAPIClient(base_url=self.settings.api_url, api_key=self.settings.api_key) as client:
            try:
                return await client.submit_pact(
                    wallet_id=self.settings.wallet_id,
                    intent=intent,
                    original_intent=original_intent or intent,
                    name=name,
                    execution_plan=execution_plan,
                    spec=spec,
                )
            except TypeError:
                return await client.submit_pact(wallet_id=self.settings.wallet_id, intent=intent, spec=spec)

    async def get_pact(self, pact_id: str) -> dict[str, Any]:
        WalletAPIClient = _load_client_class()
        async with WalletAPIClient(base_url=self.settings.api_url, api_key=self.settings.api_key) as client:
            return await _call_first(client, ["get_pact", "get_pact_detail"], pact_id)

    async def list_balances(self, force_refresh: bool = False) -> Any:
        WalletAPIClient = _load_client_class()
        async with WalletAPIClient(base_url=self.settings.api_url, api_key=self.settings.api_key) as client:
            return await self._list_balances(client, force_refresh=force_refresh)

    async def transfer_tokens(
        self,
        pact_api_key: str,
        pact_id: str,
        chain_id: str,
        token_id: str,
        dst_addr: str,
        amount: str,
        req_id: str,
        src_addr: str = "",
        description: str = "",
    ) -> dict[str, Any]:
        WalletAPIClient = _load_client_class()
        async with WalletAPIClient(base_url=self.settings.api_url, api_key=pact_api_key) as client:
            try:
                return await client.transfer_tokens(
                    self.settings.wallet_id,
                    chain_id=chain_id,
                    dst_addr=dst_addr,
                    src_addr=src_addr,
                    token_id=token_id,
                    amount=amount,
                    request_id=req_id,
                    description=description,
                )
            except TypeError:
                return await client.transfer_tokens(
                    wallet_uuid=self.settings.wallet_id,
                    chain_id=chain_id,
                    dst_addr=dst_addr,
                    src_addr=src_addr,
                    token_id=token_id,
                    amount=amount,
                    request_id=req_id,
                    description=description,
                )

    async def contract_call(self, pact_api_key: str, chain_id: str, contract_addr: str, calldata: str, req_id: str, value: str = "0") -> dict[str, Any]:
        WalletAPIClient = _load_client_class()
        async with WalletAPIClient(base_url=self.settings.api_url, api_key=pact_api_key) as client:
            try:
                return await client.contract_call(
                    wallet_uuid=self.settings.wallet_id,
                    chain_id=chain_id,
                    contract_addr=contract_addr,
                    calldata=calldata,
                    value=value,
                    request_id=req_id,
                )
            except TypeError:
                return await client.contract_call(
                    self.settings.wallet_id,
                    chain_id=chain_id,
                    contract_addr=contract_addr,
                    calldata=calldata,
                    value=value,
                    request_id=req_id,
                )

    async def get_transaction_by_request_id(self, pact_api_key: str, req_id: str) -> dict[str, Any]:
        WalletAPIClient = _load_client_class()
        async with WalletAPIClient(base_url=self.settings.api_url, api_key=pact_api_key) as client:
            return await _call_first(
                client,
                ["get_transaction_by_request_id", "get_transaction_record_by_request_id", "get_user_transaction_by_request_id"],
                self.settings.wallet_id,
                req_id,
            )

    async def wait_for_completed(self, pact_api_key: str, req_id: str, timeout: int = 180) -> dict[str, Any]:
        deadline = timeout
        while deadline > 0:
            record = await self.get_transaction_by_request_id(pact_api_key, req_id)
            status = str(record.get("status") or record.get("status_display") or "")
            if status in SUCCESS_TX_STATES:
                return record
            if status in FAILED_TX_STATES:
                raise RuntimeError(f"链上交易失败: {status}")
            await asyncio.sleep(3)
            deadline -= 3
        raise TimeoutError(f"交易 {req_id} 未在 {timeout} 秒内确认")

    async def _list_addresses(self, client: Any) -> Any:
        try:
            return await _call_first(client, ["list_wallet_addresses", "list_addresses"], self.settings.wallet_id)
        except TypeError:
            return await _call_first(client, ["list_wallet_addresses", "list_addresses"], wallet_id=self.settings.wallet_id)

    async def _list_balances(self, client: Any, force_refresh: bool = False) -> Any:
        try:
            return await _call_first(client, ["list_balances", "get_balance", "list_token_balances"], wallet_id=self.settings.wallet_id, force_refresh=force_refresh)
        except TypeError:
            return await _call_first(client, ["list_balances", "get_balance", "list_token_balances"], self.settings.wallet_id)

    def _address_map(self, raw: Any) -> dict[str, str]:
        items = raw.get("data") if isinstance(raw, dict) else raw
        if isinstance(items, dict) and "result" in items:
            items = items["result"]
        if isinstance(items, dict) and "data" in items:
            items = items["data"]
        result: dict[str, str] = {}
        for item in items or []:
            chain = item.get("chain_id") or item.get("chain") or item.get("chainId")
            address = item.get("address") or item.get("addr")
            if chain and address:
                result[str(chain)] = str(address)
        return result


@dataclass
class WalletRegistry:
    yield_wallet: CAWWallet
    lp_wallet: CAWWallet
    protocol: ProtocolSettings
    yield_address: str = ""
    lp_address: str = ""

    @classmethod
    def from_settings(cls, yield_settings: WalletSettings, lp_settings: WalletSettings, protocol: ProtocolSettings) -> "WalletRegistry":
        return cls(CAWWallet(yield_settings), CAWWallet(lp_settings), protocol)

    async def verify(self) -> dict[str, Any]:
        if self.yield_wallet.settings.wallet_id and self.yield_wallet.settings.wallet_id == self.lp_wallet.settings.wallet_id:
            return {
                "ready": False,
                "reason": "必须配置两个不同的真实 Cobo Agentic Wallet，不能让两个 Agent 共用同一个钱包。",
                "wallets": {},
            }
        results = {
            "yield_optimizer": await self.yield_wallet.verify(self.protocol.chain_id),
            "lp_manager": await self.lp_wallet.verify(self.protocol.chain_id),
        }
        ready = all(item.ready for item in results.values())
        self.yield_address = results["yield_optimizer"].addresses.get(self.protocol.chain_id, "")
        self.lp_address = results["lp_manager"].addresses.get(self.protocol.chain_id, "")
        reason = "ready" if ready else "；".join(item.reason for item in results.values() if not item.ready)
        return {
            "ready": ready,
            "reason": reason,
            "wallets": {
                role: {
                    "ready": item.ready,
                    "reason": item.reason,
                    "addresses": item.addresses,
                    "balances": item.balances,
                }
                for role, item in results.items()
            },
        }

    async def seth_balances(self, force_refresh: bool = True) -> dict[str, Any]:
        # 两个 Agent 的余额分别来自各自真实 CAW 钱包。
        result: dict[str, Any] = {}
        for role in ("yield_optimizer", "lp_manager"):
            wallet = self.for_role(role)
            try:
                raw = await wallet.list_balances(force_refresh=force_refresh)
                result[role] = {"success": True, **seth_balance_summary(raw, self.protocol.native_token_id)}
            except Exception as exc:
                result[role] = {"success": False, "token_id": self.protocol.native_token_id, "amount": "0", "balances": [], "reason": str(exc)}
        return result

    def for_role(self, role: str) -> CAWWallet:
        if role == "yield_optimizer":
            return self.yield_wallet
        if role == "lp_manager":
            return self.lp_wallet
        raise KeyError(role)

