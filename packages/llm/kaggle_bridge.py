"""Private OpenAI-compatible endpoint for the owner's loaded Kaggle 35B."""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import os
import secrets
import tempfile
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, Request
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import JSONResponse, Response, StreamingResponse

from apps.api.middleware import _is_local_origin, _is_loopback
from packages.llm import kaggle, kaggle_connection
from packages.llm.provider import LLMError

MODEL = "qwen4-35b-a3b-ud-iq4-xs"
PORT = 8790
_MAX_REQUEST_BYTES = 4 * 1024 * 1024
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_MAX_REPLY_FRAME = (_MAX_RESPONSE_BYTES * 4 // 3) + 65536
_NOT_LOADED = "Kaggle model is not loaded: load it from the dashboard."
_BUSY = "Both Kaggle bridge slots are busy. Try again shortly."
_LOG = logging.getLogger(__name__)

# Network I/O runs on two kernel-side worker threads. An execute_request only
# starts or polls a job, leaving the Jupyter shell available to the dashboard.
# The HTTP target is fixed, direct, and does not follow redirects.
_KERNEL = f"""
import base64
import http.client
import json
import time
from concurrent.futures import ThreadPoolExecutor

pool = ThreadPoolExecutor(max_workers=2)
jobs = {{}}

def request(payload):
    conn = http.client.HTTPConnection("127.0.0.1", 18184, timeout=300)
    try:
        conn.request("POST", "/v1/chat/completions", payload.encode("utf-8"),
                     {{"Content-Type": "application/json"}})
        res = conn.getresponse()
        body = res.read({_MAX_RESPONSE_BYTES + 1})
        if len(body) > {_MAX_RESPONSE_BYTES}:
            return {{"state": "failed"}}
        return {{"state": "done", "status": res.status,
                 "body": base64.b64encode(body).decode("ascii")}}
    except Exception:
        return {{"state": "failed"}}
    finally:
        conn.close()

def submit(key, payload):
    now = time.monotonic()
    for old, (future, started) in list(jobs.items()):
        if future.done() and now - started > 600:
            del jobs[old]
    if sum(not future.done() for future, _ in jobs.values()) >= 2:
        return json.dumps({{"state": "busy"}})
    jobs[key] = (pool.submit(request, payload), now)
    return json.dumps({{"state": "pending"}})

def poll(key):
    job = jobs.get(key)
    if job is None:
        return json.dumps({{"state": "failed"}})
    future, _ = job
    if not future.done():
        return json.dumps({{"state": "pending"}})
    del jobs[key]
    return json.dumps(future.result())

def cancel(key):
    job = jobs.get(key)
    if job is not None and (job[0].cancel() or job[0].done()):
        del jobs[key]
    return json.dumps({{"state": "cancelled"}})
"""
_NAMESPACE = "_jobrunner_chat_bridge_v1"
_BOOTSTRAP = (
    f"(exec({_KERNEL!r}, globals().setdefault({_NAMESPACE!r}, {{}})) "
    f"if {_NAMESPACE!r} not in globals() else None)"
)
_KERNEL_OBJECT = f"globals()[{_NAMESPACE!r}]"


class ModelNotLoaded(Exception):
    """The saved Kaggle session does not have the requested server ready."""


class BridgeBusy(Exception):
    """Both bridge slots are occupied."""


@dataclass(frozen=True)
class KernelReply:
    status: int
    body: bytes


class BridgeKernel(kaggle.KaggleProvider):
    async def chat(self, payload: str) -> KernelReply:
        key = uuid4().hex
        terminal = False
        try:
            async with asyncio.timeout(self.REQUEST_TIMEOUT_S):
                result = await self._exchange(
                    f"({_BOOTSTRAP}, {_KERNEL_OBJECT}['submit']({key!r}, {payload!r}))[1]",
                    timeout=20,
                )
                while result.get("state") == "pending":
                    await asyncio.sleep(self.POLL_INTERVAL_S)
                    result = await self._exchange(
                        f"{_KERNEL_OBJECT}['poll']({key!r})", timeout=20, max_size=_MAX_REPLY_FRAME
                    )
            terminal = True
            if result.get("state") == "busy":
                raise BridgeBusy
            if result.get("state") != "done":
                raise LLMError("Kaggle did not return a completion.")
            return KernelReply(
                int(result["status"]), base64.b64decode(result["body"], validate=True)
            )
        finally:
            if not terminal:
                with suppress(LLMError):
                    await self._exchange(f"{_KERNEL_OBJECT}['cancel']({key!r})", timeout=2)


async def _open_kernel() -> BridgeKernel:
    try:
        connection = kaggle.read_connection(kaggle.connection_path())
    except LLMError:
        raise ModelNotLoaded from None
    status = await kaggle_connection.saved_status(connection)
    if status.state != "ready" or status.model != kaggle.QWEN4_MODEL:
        raise ModelNotLoaded
    return BridgeKernel(connection=connection, model=kaggle.QWEN4_MODEL)


def _write_token(path: Path) -> str:
    token = secrets.token_urlsafe(32)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".kaggle-bridge-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(token + "\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return token


def _error(status: int, code: str, message: str) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse({"error": {"code": code, "message": message}}, status, headers=headers)


def _local(request: Request) -> bool:
    host = request.headers.getlist("host")
    forwarded = request.headers.getlist("x-forwarded-host")
    origin = request.headers.getlist("origin")
    return (
        _is_loopback(request.client.host if request.client else None)
        and len(host) == 1
        and len(forwarded) <= 1
        and len(origin) <= 1
        and all(_is_local_origin(f"http://{value}") for value in host + forwarded)
        and all(_is_local_origin(value) for value in origin)
    )


def _usage(records: Iterable[dict[str, Any]]) -> tuple[int | None, int | None]:
    for record in records:
        usage = record.get("usage")
        if isinstance(usage, dict):
            prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
            return (
                prompt if type(prompt) is int and prompt >= 0 else None,
                completion if type(completion) is int and completion >= 0 else None,
            )
    return None, None


def _records(body: bytes) -> Iterable[dict[str, Any]]:
    for line in body.splitlines():
        if line.startswith(b"data:") and line[5:].strip() != b"[DONE]":
            item = json.loads(line[5:])
            if isinstance(item, dict):
                yield item


async def _chunks(body: bytes) -> AsyncIterator[bytes]:
    for line in body.splitlines(keepends=True):
        yield line


def create_app(
    *, token_file: Path | None = None, concurrency: int = 2, queue_timeout: float = 15.0
) -> FastAPI:
    if concurrency not in (1, 2):
        raise ValueError("Kaggle bridge concurrency must be 1 or 2.")
    slots = asyncio.Semaphore(concurrency)
    token = ""

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        nonlocal token
        path = token_file or Path.home() / ".config/jobrunner/kaggle-bridge.token"
        token = _write_token(path)
        yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def authorize(request: Request, next_response: RequestResponseEndpoint) -> Response:
        started = perf_counter()
        supplied = request.headers.get("authorization", "").encode()
        response: Response
        if not _local(request):
            response = _error(401, "unauthorized", "The bridge accepts loopback requests only.")
        elif not token or not hmac.compare_digest(supplied, f"Bearer {token}".encode()):
            response = _error(401, "unauthorized", "A valid bridge bearer token is required.")
        else:
            try:
                response = await next_response(request)
            except Exception:
                response = _error(502, "internal_error", "Kaggle did not return a usable response.")
        method = request.method if request.method in {"GET", "POST"} else "OTHER"
        prompt, completion = getattr(request.state, "usage", (None, None))
        _LOG.info(
            "method=%s status=%s prompt_tokens=%s completion_tokens=%s latency_ms=%.1f",
            method,
            response.status_code,
            prompt,
            completion,
            (perf_counter() - started) * 1000,
        )
        return response

    @app.get("/v1/models")
    async def models() -> dict[str, Any]:
        return {"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "kaggle"}]}

    @app.post("/v1/chat/completions", response_model=None)
    async def complete(request: Request) -> Response:
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > _MAX_REQUEST_BYTES:
                return _error(413, "invalid_request", "The completion request is too large.")
            raw.extend(chunk)
        try:
            payload = raw.decode()
            data = json.loads(payload)
        except (ValueError, UnicodeError):
            return _error(400, "invalid_request", "A JSON completion request is required.")
        if not isinstance(data, dict) or data.get("model") != MODEL:
            return _error(400, "invalid_request", "Choose the Kaggle 35B bridge model.")
        if type(data.get("stream", False)) is not bool:
            return _error(400, "invalid_request", "The stream field must be a boolean.")

        try:
            await asyncio.wait_for(slots.acquire(), timeout=queue_timeout)
        except TimeoutError:
            return _error(503, "unavailable", _BUSY)
        try:
            kernel = await _open_kernel()
            url = kernel.connection.server_url.get_secret_value().rstrip("/")
            private_values = (token, url, url.split("/")[-2])
            if any(
                value in json.dumps(data, ensure_ascii=False) for value in private_values if value
            ):
                return _error(
                    400, "invalid_request", "Remove connection credentials from the request."
                )
            result = await kernel.chat(payload)
        except ModelNotLoaded:
            return _error(503, "unavailable", _NOT_LOADED)
        except BridgeBusy:
            return _error(503, "unavailable", _BUSY)
        except TimeoutError:
            return _error(503, "unavailable", "Kaggle took too long to answer. Try again shortly.")
        finally:
            slots.release()

        if any(value.encode() in result.body for value in private_values if value):
            return _error(502, "internal_error", "Kaggle returned an unusable response.")
        if result.status != 200:
            if result.status in (429, 503):
                return _error(
                    503, "unavailable", "Kaggle has no available capacity. Try again shortly."
                )
            if 400 <= result.status < 500:
                return _error(400, "invalid_request", "Kaggle rejected the completion request.")
            return _error(502, "internal_error", "Kaggle did not return a usable response.")

        if data.get("stream"):
            if not result.body.rstrip().endswith(b"data: [DONE]"):
                return _error(502, "internal_error", "Kaggle returned an incomplete stream.")
            request.state.usage = _usage(_records(result.body))
            return StreamingResponse(
                _chunks(result.body),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache"},
            )
        completion = json.loads(result.body)
        if not isinstance(completion, dict):
            return _error(502, "internal_error", "Kaggle did not return a usable response.")
        request.state.usage = _usage((completion,))
        return Response(result.body, media_type="application/json")

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    bridge = create_app(concurrency=int(os.environ.get("JOBRUNNER_KAGGLE_BRIDGE_CONCURRENCY", "2")))
    uvicorn.run(bridge, host="127.0.0.1", port=PORT, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
