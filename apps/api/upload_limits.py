"""Limit raw request bodies on routes that accept multipart uploads."""

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request
from fastapi.routing import APIRoute
from starlette.formparsers import MultiPartException
from starlette.responses import Response
from starlette.types import Message

from apps.api.errors import ApiError
from packages.core.enums import ErrorCode


def upload_route(max_bytes: int, limit_message: str) -> type[APIRoute]:
    """A route class that caps the body before passing bytes to the form parser."""

    class LimitedUploadRoute(APIRoute):
        def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            handler = super().get_route_handler()

            async def limited(request: Request) -> Response:
                length = request.headers.get("content-length")
                if length is not None:
                    try:
                        declared = int(length)
                    except ValueError:
                        raise ApiError(
                            ErrorCode.INVALID_REQUEST, "Invalid Content-Length."
                        ) from None
                    if declared < 0:
                        raise ApiError(ErrorCode.INVALID_REQUEST, "Invalid Content-Length.")
                    if declared > max_bytes:
                        raise ApiError(ErrorCode.INVALID_REQUEST, limit_message)

                received = 0

                async def receive() -> Message:
                    nonlocal received
                    message = await request.receive()
                    if message["type"] == "http.request":
                        received += len(message.get("body", b""))
                        if received > max_bytes:
                            # Starlette closes partially spooled files on this error.
                            raise MultiPartException(limit_message)
                    return message

                return await handler(Request(request.scope, receive=receive))

            return limited

    return LimitedUploadRoute
