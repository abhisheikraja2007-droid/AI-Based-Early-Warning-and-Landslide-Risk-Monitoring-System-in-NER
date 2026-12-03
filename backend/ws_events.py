from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Set

from fastapi import WebSocket

logger = logging.getLogger("drishti.ws")


class LiveCorridorBroadcaster:
    def __init__(self) -> None:
        self._connections: Set[WebSocket] = set()
        self._seq: int = 0
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._connections.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._connections.discard(ws)

    @property
    def client_count(self) -> int:
        return len(self._connections)

    async def broadcast(self, event_type: str, payload: Dict[str, Any]) -> None:
        async with self._lock:
            self._seq += 1
            seq_id = self._seq
            targets = list(self._connections)

        if not targets:
            return

        message = {
            "seq_id": seq_id,
            "event": event_type,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "payload": payload,
        }
        stale: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(message)
            except Exception:
                stale.append(ws)
        if stale:
            async with self._lock:
                for ws in stale:
                    self._connections.discard(ws)


live_broadcaster = LiveCorridorBroadcaster()
