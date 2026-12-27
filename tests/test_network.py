"""Crawling waits while the machine has no network, instead of failing every board."""

from __future__ import annotations

import errno
import socket
from unittest.mock import AsyncMock

import pytest

from apps.worker import run
from packages.core import network
from packages.core.worker_controls import ALL_WORKER_KINDS, WorkerControlsState

has_network = network.has_network  # `conftest` replaces it for every test


class Routes:
    """Stands in for `socket.socket`: only the named families have a route."""

    def __init__(self, *families: int) -> None:
        self.families = families

    def __call__(self, family: int, kind: int) -> Routes:
        assert kind == socket.SOCK_DGRAM  # A stream socket would send a packet.
        self.family = family
        return self

    def __enter__(self) -> Routes:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def connect(self, _address: tuple[str, int]) -> None:
        if self.family not in self.families:
            raise OSError(errno.ENETUNREACH, "Network is unreachable")


@pytest.mark.parametrize(
    ("families", "expected"),
    [((), False), ((socket.AF_INET,), True), ((socket.AF_INET6,), True)],
)
def test_one_route_of_either_kind_is_a_network(monkeypatch, families, expected):
    monkeypatch.setattr(network.socket, "socket", Routes(*families))
    assert has_network() is expected


def test_without_a_network_only_the_crawling_kinds_wait():
    kinds = [*ALL_WORKER_KINDS, "verify_careers_correction"]
    controls = WorkerControlsState()
    assert controls.active_kinds(kinds) == kinds
    assert controls.active_kinds(kinds, has_network=False) == [
        "rescore",
        "apply",
        "inbox",
        "interview_prep",
    ]


async def test_a_worker_leaves_crawling_unclaimed_while_offline(monkeypatch):
    claimable: list[str] = []

    async def claim(_session, *, kinds, **_):
        claimable.extend(kinds)

    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(run.core_db, "get_sessionmaker", lambda: lambda: session)
    monkeypatch.setattr(run, "claim_task", claim)
    monkeypatch.setattr(run, "close_abandoned_runs", AsyncMock(return_value=[]))
    monkeypatch.setattr(network, "has_network", lambda: False)

    assert await run.run_once(worker_id="offline") is False
    assert "rescore" in claimable
    assert not {"crawl_company", "discover_company"} & set(claimable)
