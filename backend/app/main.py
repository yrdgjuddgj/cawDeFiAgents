from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .agents.runtime import AgentRuntime
from .agents.tools import AgentToolFactory
from .api.routes import create_router
from .caw import WalletRegistry
from .config import load_config
from .db import Database
from .defi.aave import AaveAdapter
from .defi.uniswap import UniswapV3Adapter
from .events import EventBus


config = load_config()
db = Database(config.database_path)
events = EventBus()
wallets = WalletRegistry.from_settings(config.yield_wallet, config.lp_wallet, config.protocols)
aave = AaveAdapter(config.protocols)
uniswap = UniswapV3Adapter(config.protocols)
tool_factory = AgentToolFactory(config=config, db=db, events=events, wallets=wallets, aave=aave, uniswap=uniswap)
runtime = AgentRuntime(config=config, db=db, events=events, tools=tool_factory)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await runtime.start()
    yield
    await runtime.stop()


app = FastAPI(
    title="CAW DeFi Portfolio Dual Agent",
    description="Yield Optimizer Agent + LP Manager Agent powered by Cobo Agentic Wallet.",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(create_router(runtime, db, events))


@app.get("/")
async def root():
    return {"name": "CAW DeFi Portfolio Dual Agent", "status_url": "/api/status"}

