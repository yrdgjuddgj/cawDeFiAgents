from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from .abi import deadline, encode_call
from ..config import ProtocolSettings


MAX_UINT128 = 2**128 - 1


@dataclass
class LPSnapshot:
    fee_apr_bps: int
    risk_bps: int
    adjusted_apy_bps: int
    details: dict[str, Any]


class UniswapV3Adapter:
    def __init__(self, settings: ProtocolSettings):
        self.settings = settings

    async def query_lp_apr(self) -> LPSnapshot:
        details: dict[str, Any] = {
            "source": "Uniswap V3 Sepolia pool state + configured testnet fee APR",
            "pool_address": self.settings.uniswap_pool_address,
            "fee": self.settings.uniswap_pool_fee,
        }
        if self.settings.sepolia_rpc_url and self.settings.uniswap_pool_address:
            try:
                details.update(await asyncio.to_thread(self._read_pool_state_sync))
            except Exception as exc:
                # RPC 或池合约读取失败时保留配置 APR，并把真实池状态标记为不可用。
                details.update({"available": False, "reason": f"Uniswap V3 Sepolia 池状态读取失败: {exc}"})
        else:
            details.update({"available": False, "reason": "缺少 SEPOLIA_RPC_URL 或 UNISWAP_POOL_ADDRESS，无法读取真实池状态"})
        risk_bps = 300
        fee_bps = int(self.settings.estimated_lp_fee_apr_bps)
        return LPSnapshot(fee_apr_bps=fee_bps, risk_bps=risk_bps, adjusted_apy_bps=fee_bps - risk_bps, details=details)

    def build_approve_calldata(self, spender: str, amount_raw: int) -> str:
        return encode_call("approve(address,uint256)", ["address", "uint256"], [spender, amount_raw])

    def build_mint_calldata(
        self,
        token0: str,
        token1: str,
        tick_lower: int,
        tick_upper: int,
        amount0_desired: int,
        amount1_desired: int,
        recipient: str,
        amount0_min: int = 0,
        amount1_min: int = 0,
    ) -> str:
        params = (
            token0,
            token1,
            self.settings.uniswap_pool_fee,
            tick_lower,
            tick_upper,
            amount0_desired,
            amount1_desired,
            amount0_min,
            amount1_min,
            recipient,
            deadline(),
        )
        return encode_call(
            "mint((address,address,uint24,int24,int24,uint256,uint256,uint256,uint256,address,uint256))",
            ["(address,address,uint24,int24,int24,uint256,uint256,uint256,uint256,address,uint256)"],
            [params],
        )

    def build_collect_calldata(self, token_id: int, recipient: str) -> str:
        params = (token_id, recipient, MAX_UINT128, MAX_UINT128)
        return encode_call("collect((uint256,address,uint128,uint128))", ["(uint256,address,uint128,uint128)"], [params])

    def build_decrease_liquidity_calldata(self, token_id: int, liquidity: int, amount0_min: int = 0, amount1_min: int = 0) -> str:
        params = (token_id, liquidity, amount0_min, amount1_min, deadline())
        return encode_call("decreaseLiquidity((uint256,uint128,uint256,uint256,uint256))", ["(uint256,uint128,uint256,uint256,uint256)"], [params])

    def build_burn_calldata(self, token_id: int) -> str:
        return encode_call("burn(uint256)", ["uint256"], [token_id])

    def build_swap_exact_input_single_calldata(
        self,
        token_in: str,
        token_out: str,
        recipient: str,
        amount_in: int,
        amount_out_minimum: int,
        sqrt_price_limit_x96: int = 0,
    ) -> str:
        params = (
            token_in,
            token_out,
            self.settings.uniswap_pool_fee,
            recipient,
            amount_in,
            amount_out_minimum,
            sqrt_price_limit_x96,
        )
        return encode_call(
            "exactInputSingle((address,address,uint24,address,uint256,uint256,uint160))",
            ["(address,address,uint24,address,uint256,uint256,uint160)"],
            [params],
        )

    def _read_pool_state_sync(self) -> dict[str, Any]:
        try:
            from web3 import Web3
        except Exception as exc:
            return {"available": False, "reason": f"缺少 web3 依赖: {exc}"}
        abi = [
            {
                "inputs": [],
                "name": "slot0",
                "outputs": [
                    {"internalType": "uint160", "name": "sqrtPriceX96", "type": "uint160"},
                    {"internalType": "int24", "name": "tick", "type": "int24"},
                    {"internalType": "uint16", "name": "observationIndex", "type": "uint16"},
                    {"internalType": "uint16", "name": "observationCardinality", "type": "uint16"},
                    {"internalType": "uint16", "name": "observationCardinalityNext", "type": "uint16"},
                    {"internalType": "uint8", "name": "feeProtocol", "type": "uint8"},
                    {"internalType": "bool", "name": "unlocked", "type": "bool"},
                ],
                "stateMutability": "view",
                "type": "function",
            },
            {
                "inputs": [],
                "name": "liquidity",
                "outputs": [{"internalType": "uint128", "name": "", "type": "uint128"}],
                "stateMutability": "view",
                "type": "function",
            },
        ]
        web3 = Web3(Web3.HTTPProvider(self.settings.sepolia_rpc_url, request_kwargs={"timeout": 10}))
        pool = web3.eth.contract(address=Web3.to_checksum_address(self.settings.uniswap_pool_address), abi=abi)
        slot0 = pool.functions.slot0().call()
        liquidity = pool.functions.liquidity().call()
        return {
            "available": True,
            "sqrt_price_x96": str(slot0[0]),
            "current_tick": int(slot0[1]),
            "liquidity": str(liquidity),
        }

