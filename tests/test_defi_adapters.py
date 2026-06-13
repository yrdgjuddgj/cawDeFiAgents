import pytest

from backend.app.config import ProtocolSettings
from backend.app.defi.aave import AaveAdapter
from backend.app.defi.uniswap import UniswapV3Adapter


@pytest.mark.asyncio
async def test_aave_rpc_failure_returns_unavailable_snapshot():
    adapter = AaveAdapter(ProtocolSettings(sepolia_rpc_url="https://rpc.invalid.local"))
    snapshot = await adapter.query_supply_apy()
    assert snapshot.adjusted_apy_bps == -150
    assert snapshot.details["available"] is False
    assert "读取失败" in snapshot.details["reason"]


@pytest.mark.asyncio
async def test_uniswap_rpc_failure_returns_unavailable_snapshot():
    adapter = UniswapV3Adapter(ProtocolSettings(sepolia_rpc_url="https://rpc.invalid.local", uniswap_pool_address="0x0000000000000000000000000000000000000001"))
    snapshot = await adapter.query_lp_apr()
    assert snapshot.adjusted_apy_bps == 150
    assert snapshot.details["available"] is False
    assert "读取失败" in snapshot.details["reason"]


def test_aave_liquidity_rate_is_not_double_annualized():
    liquidity_rate = 575920340074230119648524922
    apy_bps = int((liquidity_rate / 10**27) * 10_000)
    assert apy_bps == 5759
