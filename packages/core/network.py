"""Whether this machine has a network at all, asked without sending anything."""

from __future__ import annotations

import socket

import structlog

log = structlog.get_logger(__name__)

#: Reserved for documentation (RFC 5737, RFC 3849): no host answers on them.
_NOWHERE = ((socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1"))
_DISCARD_PORT = 9

_last: bool | None = None


def has_network() -> bool:
    """False while there is no route out: Wi-Fi off, or the Mac half awake while shut.

    Connecting a datagram socket only looks up a route, so no packet leaves.
    A network that is up but leads nowhere still counts as one.
    """
    global _last
    found = any(_has_route(family, address) for family, address in _NOWHERE)
    if found != _last and not (found and _last is None):
        log.info("network_back" if found else "network_gone_crawling_waits")
    _last = found
    return found


def _has_route(family: socket.AddressFamily, address: str) -> bool:
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.connect((address, _DISCARD_PORT))
    except OSError:
        return False
    return True
