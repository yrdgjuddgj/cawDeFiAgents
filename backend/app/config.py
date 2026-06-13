from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _csv_env(name: str, default: str = "") -> list[str]:
    value = _env(name, default)
    return [item.strip() for item in value.split(",") if item.strip()]


@dataclass(frozen=True)
class WalletSettings:
    role: str
    api_url: str
    api_key: str
    wallet_id: str

    @property
    def configured(self) -> bool:
        return all([self.api_url, self.api_key, self.wallet_id])


@dataclass(frozen=True)
class ProtocolSettings:
    chain_id: str = "SETH"
    native_token_id: str = "SETH"
    caw_usdc_token_id: str = "SETH_USDC"
    caw_usdc_address: str = "0x1c7d4b196cb0c7b01d743fbc6116a902379c7238"
    weth_address: str = "0xfff9976782d46cc05630d1f6ebab18b2324d6b14"
    uniswap_v3_factory: str = "0x0227628f3f023bb0b980b67d528571c95c6dac1c"
    uniswap_position_manager: str = "0x1238536071e1c677a632429e3655c799b22cda52"
    uniswap_swap_router: str = "0x3bfa4769fb09eefc5a80d6e87c3b9c650f7ae48e"
    uniswap_quoter_v2: str = "0xed1f6473345f45b75f8179591dd5ba1888cf2fb3"
    uniswap_pool_address: str = ""
    uniswap_pool_fee: int = 3000
    uniswap_default_tick_width: int = 1200
    estimated_lp_fee_apr_bps: int = 450
    aave_pool: str = "0x6ae43d3271ff6888e7fc43fd7321a503ff738951"
    aave_data_provider: str = "0x3e9708d80f7b3e43118013075f7e95ce3ab31f31"
    aave_weth_address: str = "0xC558DBdd856501FCd9aaF1E62eae57A9F0629a3c"
    aave_weth_gateway: str = "0x387d311e47e80b498169e6fb51d3193167d89F7D"
    aave_weth_a_token: str = "0x5b071b590a59395fE4025A0Ccc1FcC931AAc1830"
    sepolia_rpc_url: str = ""

    @property
    def allowed_contracts(self) -> list[str]:
        base = [
            self.caw_usdc_address,
            self.weth_address,
            self.uniswap_v3_factory,
            self.uniswap_position_manager,
            self.uniswap_swap_router,
            self.uniswap_quoter_v2,
            self.aave_pool,
            self.aave_data_provider,
            self.aave_weth_address,
            self.aave_weth_gateway,
            self.aave_weth_a_token,
        ]
        if self.uniswap_pool_address:
            base.append(self.uniswap_pool_address)
        return sorted({addr.lower() for addr in base if addr})


@dataclass(frozen=True)
class AppConfig:
    env: str = field(default_factory=lambda: _env("APP_ENV", "dev"))
    database_path: Path = field(default_factory=lambda: Path(_env("DATABASE_PATH", "data/portfolio_agent.sqlite3")))
    cors_origins: list[str] = field(default_factory=lambda: _csv_env("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"))
    loop_interval_seconds: int = field(default_factory=lambda: int(_env("AGENT_LOOP_INTERVAL_SECONDS", "60")))
    strategy_review_interval_seconds: int = field(default_factory=lambda: int(_env("STRATEGY_REVIEW_INTERVAL_SECONDS", _env("AGENT_LOOP_INTERVAL_SECONDS", "60"))))
    caw_verify_timeout_seconds: int = field(default_factory=lambda: int(_env("CAW_VERIFY_TIMEOUT_SECONDS", "20")))
    llm_turn_timeout_seconds: int = field(default_factory=lambda: int(_env("LLM_TURN_TIMEOUT_SECONDS", "120")))
    llm_base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL"))
    llm_api_key: str = field(default_factory=lambda: _env("LLM_API_KEY"))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "gpt-4.1-mini"))
    llm_temperature: float = field(default_factory=lambda: float(_env("LLM_TEMPERATURE", "0.2")))
    max_tool_calls_per_turn: int = field(default_factory=lambda: int(_env("MAX_TOOL_CALLS_PER_TURN", "6")))
    yield_wallet: WalletSettings = field(
        default_factory=lambda: WalletSettings(
            role="yield_optimizer",
            api_url=_env("YIELD_CAW_API_URL", _env("AGENT_WALLET_API_URL", "https://api.agenticwallet.cobo.com")),
            api_key=_env("YIELD_CAW_API_KEY"),
            wallet_id=_env("YIELD_CAW_WALLET_ID"),
        )
    )
    lp_wallet: WalletSettings = field(
        default_factory=lambda: WalletSettings(
            role="lp_manager",
            api_url=_env("LP_CAW_API_URL", _env("AGENT_WALLET_API_URL", "https://api.agenticwallet.cobo.com")),
            api_key=_env("LP_CAW_API_KEY"),
            wallet_id=_env("LP_CAW_WALLET_ID"),
        )
    )
    protocols: ProtocolSettings = field(
        default_factory=lambda: ProtocolSettings(
            chain_id=_env("CHAIN_ID", "SETH"),
            native_token_id=_env("NATIVE_TOKEN_ID", "SETH"),
            caw_usdc_token_id=_env("CAW_USDC_TOKEN_ID", "SETH_USDC"),
            caw_usdc_address=_env("CAW_USDC_ADDRESS", "0x1c7d4b196cb0c7b01d743fbc6116a902379c7238"),
            weth_address=_env("WETH_ADDRESS", "0xfff9976782d46cc05630d1f6ebab18b2324d6b14"),
            uniswap_v3_factory=_env("UNISWAP_V3_FACTORY", "0x0227628f3f023bb0b980b67d528571c95c6dac1c"),
            uniswap_position_manager=_env("UNISWAP_POSITION_MANAGER", "0x1238536071e1c677a632429e3655c799b22cda52"),
            uniswap_swap_router=_env("UNISWAP_SWAP_ROUTER", "0x3bfa4769fb09eefc5a80d6e87c3b9c650f7ae48e"),
            uniswap_quoter_v2=_env("UNISWAP_QUOTER_V2", "0xed1f6473345f45b75f8179591dd5ba1888cf2fb3"),
            uniswap_pool_address=_env("UNISWAP_POOL_ADDRESS"),
            uniswap_pool_fee=int(_env("UNISWAP_POOL_FEE", "3000")),
            uniswap_default_tick_width=int(_env("UNISWAP_DEFAULT_TICK_WIDTH", "1200")),
            estimated_lp_fee_apr_bps=int(_env("UNISWAP_ESTIMATED_FEE_APR_BPS", "450")),
            aave_pool=_env("AAVE_POOL", "0x6ae43d3271ff6888e7fc43fd7321a503ff738951"),
            aave_data_provider=_env("AAVE_DATA_PROVIDER", "0x3e9708d80f7b3e43118013075f7e95ce3ab31f31"),
            aave_weth_address=_env("AAVE_WETH_ADDRESS", "0xC558DBdd856501FCd9aaF1E62eae57A9F0629a3c"),
            aave_weth_gateway=_env("AAVE_WETH_GATEWAY", "0x387d311e47e80b498169e6fb51d3193167d89F7D"),
            aave_weth_a_token=_env("AAVE_WETH_A_TOKEN", "0x5b071b590a59395fE4025A0Ccc1FcC931AAc1830"),
            sepolia_rpc_url=_env("SEPOLIA_RPC_URL"),
        )
    )

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key and self.llm_model)


def load_config() -> AppConfig:
    return AppConfig()

