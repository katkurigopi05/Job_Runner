"""One kept WebSocket to a Kaggle kernel, for the questions one request asks."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, suppress
from typing import Any

from websockets.asyncio.client import ClientConnection


class KernelLink:
    """One kernel connection, opened when first asked and asked one thing at a time.

    Opening one took 0.3 to 0.4 s on 2026-12-27 and a question on an open one
    0.1 s, so a request asks all its questions here. A failed question drops the
    connection, and the next one opens another.
    """

    def __init__(self, opened: Callable[[], AbstractAsyncContextManager[ClientConnection]]) -> None:
        self._opened = opened
        self._lock = asyncio.Lock()
        self._held: AbstractAsyncContextManager[ClientConnection] | None = None
        self._socket: ClientConnection | None = None

    async def ask(self, message_id: str, request: str) -> dict[str, Any]:
        """The kernel's `execute_reply` to `request`."""
        async with self._lock:
            try:
                if self._socket is None:
                    held = self._opened()
                    self._socket, self._held = await held.__aenter__(), held
                await self._socket.send(request)
                while True:
                    # A reply that came after its question timed out has another id.
                    message = json.loads(await self._socket.recv())
                    if message.get("parent_header", {}).get("msg_id") != message_id:
                        continue
                    kind = message.get("msg_type", message.get("header", {}).get("msg_type"))
                    if kind == "execute_reply":
                        return dict(message["content"])
            except BaseException:
                # A time limit arrives as a cancel. The connection may be dead by then.
                await self.close()
                raise

    async def close(self) -> None:
        held, self._held, self._socket = self._held, None, None
        if held is not None:
            with suppress(Exception):
                await held.__aexit__(None, None, None)
