from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class EventBus:
    history_limit: int = 300
    _subscribers: set[asyncio.Queue[str]] = field(default_factory=set)
    _history: list[dict[str, Any]] = field(default_factory=list)

    async def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        event = {"type": event_type, "payload": payload, "created_at": utc_now()}
        self._history.append(event)
        self._history = self._history[-self.history_limit :]
        encoded = json.dumps(event, ensure_ascii=False)
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(encoded)
            except asyncio.QueueFull:
                self._subscribers.discard(queue)

    def history(self) -> list[dict[str, Any]]:
        return list(self._history)

    async def subscribe(self):
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=100)
        self._subscribers.add(queue)
        try:
            for item in self._history[-50:]:
                yield json.dumps(item, ensure_ascii=False)
            while True:
                yield await queue.get()
        finally:
            self._subscribers.discard(queue)

