"""Connect to a checked public address while retaining the origin's TLS identity."""

from __future__ import annotations

import asyncio
import socket

import httpx

from packages.core.careers import public_address, public_url_host
from packages.crawler.fetch import Blocked


class PublicTransport(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        # A connection keyed by IP must never be reused across TLS origins.
        self.transport = httpx.AsyncHTTPTransport(
            trust_env=False, limits=httpx.Limits(max_keepalive_connections=0)
        )
        self.refused = False

    async def addresses(self, url: httpx.URL) -> list[str]:
        try:
            host = public_url_host(str(url))
            records = await asyncio.get_running_loop().getaddrinfo(
                host,
                url.port or (443 if url.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
            addresses = list(
                dict.fromkeys(
                    str(record[4][0])
                    for record in records
                    if record[0] in (socket.AF_INET, socket.AF_INET6)
                )
            )
            if not addresses or not all(public_address(address) for address in addresses):
                raise ValueError("Destination must resolve to public addresses.")
        except (OSError, ValueError) as exc:
            self.refused = True
            raise Blocked("The URL must resolve to a public destination.") from exc
        return addresses

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        addresses = await self.addresses(request.url)
        failure: httpx.ConnectError | httpx.ConnectTimeout | None = None
        for address in addresses:
            pinned = httpx.Request(
                request.method,
                request.url.copy_with(host=address),
                headers=request.headers,
                stream=request.stream,
                extensions={**request.extensions, "sni_hostname": request.url.host},
            )
            try:
                return await self.transport.handle_async_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                failure = exc
        assert failure is not None
        raise failure

    async def aclose(self) -> None:
        await self.transport.aclose()
