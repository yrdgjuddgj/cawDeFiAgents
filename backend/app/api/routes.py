from __future__ import annotations

import asyncio
from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..agents.runtime import AgentRuntime
from ..db import Database
from ..events import EventBus


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, description="用户持续运行目标")


def create_router(runtime: AgentRuntime, db: Database, events: EventBus) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/status")
    async def status():
        return runtime.status()

    @router.post("/chat")
    async def chat(request: ChatRequest):
        goal = await runtime.set_goal(request.message)
        return {"success": True, "goal": goal, "message": "目标已保存，Yield Optimizer Agent 已被立即唤醒。"}

    @router.get("/agents")
    async def agents():
        return {"agents": db.list_agent_states()}

    @router.get("/tasks")
    async def tasks():
        return {"tasks": db.list_tasks()}

    @router.get("/pacts")
    async def pacts():
        # 只刷新最近的非终态 pact，并给 CAW 查询设置短超时，避免钱包 API 慢时拖垮整个前端刷新。
        for pact in db.list_pacts(12):
            pact_id = pact.get("external_pact_id")
            if not pact_id or pact.get("approval_status") in {"rejected", "revoked", "expired", "approved_completed"}:
                continue
            try:
                wallet = runtime.tools.wallets.for_role(pact["role"])
                remote = await asyncio.wait_for(wallet.get_pact(pact_id), timeout=2.5)
                status = remote.get("status") or remote.get("status_display") or pact.get("status")
                api_key = remote.get("api_key", "")
                status_changed = status and status != pact.get("status")
                if status and (status_changed or api_key):
                    db.update_pact_status(pact_id, str(status), str(api_key or ""))
                if status_changed and str(status).lower().replace(" ", "_") == "active":
                    runtime.wake()
            except Exception:
                # CAW 状态刷新失败时返回本地缓存状态，前端仍能展示已有数据。
                continue
        return {"pacts": db.list_pacts()}

    @router.get("/positions")
    async def positions():
        return {"positions": db.list_positions()}

    @router.get("/reports")
    async def reports():
        return {"reports": db.list_reports()}

    @router.get("/agent-seth-balances")
    async def agent_seth_balances():
        # 立即返回缓存余额，并在后台异步刷新真实 CAW 余额。
        return {"balances": runtime.cached_seth_balances()}

    @router.get("/transactions")
    async def transactions():
        return {"transactions": db.list_transactions()}

    @router.get("/yield-snapshots")
    async def yield_snapshots():
        return {"snapshots": db.list_yield_snapshots()}

    @router.get("/audit-logs")
    async def audit_logs():
        return {"audit_logs": db.list_audits()}

    @router.get("/events")
    async def event_stream():
        async def generator():
            async for item in events.subscribe():
                yield f"data: {item}\n\n"

        return StreamingResponse(generator(), media_type="text/event-stream")

    return router

