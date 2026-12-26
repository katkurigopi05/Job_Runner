"""Make every model, embedder and outside connection fail, and count the attempts."""
from __future__ import annotations

import socket
from collections import Counter
from typing import Any

from evalkit.guard import DB_PORT

_LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class Calls:
    """Attempts since the last `take()`, by kind: llm, embedder, network."""

    def __init__(self) -> None:
        self._seen: Counter[str] = Counter()

    def note(self, kind: str) -> None:
        self._seen[kind] += 1

    def take(self) -> dict[str, int]:
        seen, self._seen = dict(self._seen), Counter()
        return seen


class BlockedConnection(OSError):
    pass


def _failing_provider(calls: Calls, selected: str) -> Any:
    from packages.llm.provider import LLMError

    class FailingProvider:
        name = selected
        model = "eval-blocked"
        base_url = "http://localhost:11434"

        async def complete(self, *args: Any, **kwargs: Any) -> str:
            calls.note("llm")
            raise LLMError("blocked by the evaluation")

        async def complete_json(self, *args: Any, **kwargs: Any) -> Any:
            calls.note("llm")
            raise LLMError("blocked by the evaluation")

        async def stream(self, *args: Any, **kwargs: Any) -> Any:
            calls.note("llm")
            raise LLMError("blocked by the evaluation")
            yield ""  # pragma: no cover - makes this an async generator

    return FailingProvider()


def _block_embedders(calls: Calls) -> None:
    """Every embedder class fails, however the code under test obtains one.

    The sentence model fails as it is loaded, which is what a missing model does.
    """
    from packages.matching import embed

    def refuse(self: Any, *args: Any, **kwargs: Any) -> Any:
        calls.note("embedder")
        raise RuntimeError("embedder blocked by the evaluation")

    embed.SentenceTransformerEmbedder.__init__ = refuse  # type: ignore[method-assign]
    embed.SentenceTransformerEmbedder.encode = refuse  # type: ignore[method-assign]
    embed.LexicalEmbedder.encode = refuse  # type: ignore[method-assign]
    embed.set_embedder(None)


def forget_failed_load() -> None:
    """The app remembers a failed load; forgetting it makes each question try again."""
    from packages.matching import retrieve

    if not hasattr(retrieve, "_sentence_transformer_failed"):
        raise RuntimeError("the embedder's failure flag moved; update evalkit/blocks.py")
    retrieve._sentence_transformer_failed = False


def _block_sockets(calls: Calls) -> None:
    connect, connect_ex, lookup = (
        socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo,
    )

    def allowed(address: Any) -> bool:
        return isinstance(address, tuple) and address[0] in _LOOPBACK and address[1] == DB_PORT

    def checked(original: Any) -> Any:
        def call(self: socket.socket, address: Any) -> Any:
            if allowed(address):
                return original(self, address)
            calls.note("network")
            raise BlockedConnection("connection blocked by the evaluation")
        return call

    def checked_lookup(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host in _LOOPBACK:
            return lookup(host, port, *args, **kwargs)
        calls.note("network")
        raise BlockedConnection("lookup blocked by the evaluation")

    socket.socket.connect = checked(connect)  # type: ignore[method-assign]
    socket.socket.connect_ex = checked(connect_ex)  # type: ignore[method-assign]
    socket.getaddrinfo = checked_lookup


def install(calls: Calls) -> None:
    from packages.core.config import get_settings
    from packages.llm import provider

    provider._build_provider = lambda name=None: _failing_provider(
        calls, (name or get_settings().llm_provider).lower()
    )
    _block_embedders(calls)
    _block_sockets(calls)
