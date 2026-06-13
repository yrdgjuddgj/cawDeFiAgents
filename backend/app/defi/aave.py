from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from .abi import encode_call
from ..config import ProtocolSettings


RAY = 10**27

@dataclass
class AaveSnapshot:
    apy_bps: int
    risk_bps: int
    adjusted_apy_bps: int
    details: dict[str, Any]


class AaveAdapter:
    def __init__(self, settings: ProtocolSettings):
        self.settings = settings

    async def query_supply_apy(self) -> AaveSnapshot:
        if not self.settings.sepolia_rpc_url:
            return AaveSnapshot(
                apy_bps=0,
                risk_bps=150,
                adjusted_apy_bps=-150,
                details={"available": False, "asset": self.settings.aave_weth_address, "reason": "缺少 SEPOLIA_RPC_URL，无法读取真实 Aave Sepolia WETH 链上数据"},
            )
        try:
            return await asyncio.to_thread(self._query_supply_apy_sync)
        except Exception as exc:
            # RPC 或合约读取失败时降级为不可用快照，避免中断 Agent 自主巡检。
            return AaveSnapshot(0, 150, -150, {"available": False, "asset": self.settings.aave_weth_address, "reason": f"Aave Sepolia WETH 链上数据读取失败: {exc}"})

    def build_approve_atoken_calldata(self, amount_raw: int) -> str:
        return encode_call("approve(address,uint256)", ["address", "uint256"], [self.settings.aave_weth_gateway, amount_raw])

    def build_deposit_eth_calldata(self, on_behalf_of: str, referral_code: int = 0) -> str:
        return encode_call(
            "depositETH(address,address,uint16)",
            ["address", "address", "uint16"],
            [self.settings.aave_pool, on_behalf_of, referral_code],
        )

    def build_withdraw_eth_calldata(self, amount_raw: int, recipient: str) -> str:
        return encode_call(
            "withdrawETH(address,uint256,address)",
            ["address", "uint256", "address"],
            [self.settings.aave_pool, amount_raw, recipient],
        )

    def _query_supply_apy_sync(self) -> AaveSnapshot:
        try:
            from web3 import Web3
        except Exception as exc:
            return AaveSnapshot(0, 150, -150, {"available": False, "asset": self.settings.aave_weth_address, "reason": f"缺少 web3 依赖: {exc}"})
        abi = [
            {
                "inputs": [{"internalType": "address", "name": "asset", "type": "address"}],
                "name": "getReserveData",
                "outputs": [
                    {"internalType": "uint256", "name": "unbacked", "type": "uint256"},
                    {"internalType": "uint256", "name": "accruedToTreasuryScaled", "type": "uint256"},
                    {"internalType": "uint256", "name": "totalAToken", "type": "uint256"},
                    {"internalType": "uint256", "name": "totalStableDebt", "type": "uint256"},
                    {"internalType": "uint256", "name": "totalVariableDebt", "type": "uint256"},
                    {"internalType": "uint256", "name": "liquidityRate", "type": "uint256"},
                    {"internalType": "uint256", "name": "variableBorrowRate", "type": "uint256"},
                    {"internalType": "uint256", "name": "stableBorrowRate", "type": "uint256"},
                    {"internalType": "uint256", "name": "averageStableBorrowRate", "type": "uint256"},
                    {"internalType": "uint256", "name": "liquidityIndex", "type": "uint256"},
                    {"internalType": "uint256", "name": "variableBorrowIndex", "type": "uint256"},
                    {"internalType": "uint40", "name": "lastUpdateTimestamp", "type": "uint40"},
                ],
                "stateMutability": "view",
                "type": "function",
            }
        ]
        web3 = Web3(Web3.HTTPProvider(self.settings.sepolia_rpc_url, request_kwargs={"timeout": 10}))
        contract = web3.eth.contract(address=Web3.to_checksum_address(self.settings.aave_data_provider), abi=abi)
        reserve = contract.functions.getReserveData(Web3.to_checksum_address(self.settings.aave_weth_address)).call()
        liquidity_rate = int(reserve[5])
        # Aave liquidityRate 已经是 ray 精度的年化利率，不需要再乘秒数。
        apy_bps = int((liquidity_rate / RAY) * 10_000)
        risk_bps = 150
        return AaveSnapshot(
            apy_bps=apy_bps,
            risk_bps=risk_bps,
            adjusted_apy_bps=apy_bps - risk_bps,
            details={
                "available": True,
                "source": "Aave V3 Sepolia PoolDataProvider.getReserveData WETH",
                "asset": self.settings.aave_weth_address,
                "gateway": self.settings.aave_weth_gateway,
                "liquidity_rate_ray": str(liquidity_rate),
            },
        )

