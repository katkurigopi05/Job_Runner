"""Call a loaded Kaggle notebook model through its authenticated Jupyter kernel.

The session URL embeds a credential in its *path*. It is held as a secret,
never logged, never put in an exception, and never sent to another host.
The notebook helper is installed explicitly; no model is loaded automatically.
"""

from __future__ import annotations

import ast
import asyncio
import json
import logging
import os
import re
import ssl
import stat
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from copy import copy
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from time import monotonic
from typing import Any, Literal, Self, TypeVar
from uuid import UUID, uuid4

import certifi
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from websockets.asyncio.client import connect as WebSocketConnect
from websockets.exceptions import InvalidStatus

from packages.llm import admission, timing
from packages.llm.audit import record
from packages.llm.cards import CARDS
from packages.llm.kaggle_link import KernelLink
from packages.llm.kaggle_metrics import KaggleMetrics, metrics_expression
from packages.llm.prompts import identify
from packages.llm.provider import DEFAULT_TEMPERATURE, AnswerCutOff, LLMError, PromptTooLong

MODEL = "unsloth/Qwen3-8B-bnb-4bit"
QWEN38_MODEL = "unsloth/Qwen3.8-27B-GGUF:UD-Q6_K"
QWEN4_MODEL = "unsloth/Qwen4-35B-A3B-GGUF:UD-IQ4_XS"
DEFAULT_MODEL = QWEN4_MODEL

# Preserve the health probe's helper order, with explicit-only models last.
_MODEL_CARDS = sorted(CARDS.values(), key=lambda card: (not card.loadable, card.id))
HELPERS = {card.id: card.helper for card in _MODEL_CARDS}
MODEL_LABELS = {card.id: card.label for card in _MODEL_CARDS}
LOADABLE = tuple(
    card.id for card in sorted(_MODEL_CARDS, key=lambda card: card.order) if card.loadable
)
CONTEXT_TOKENS = {card.id: card.context_tokens for card in _MODEL_CARDS}
MAX_ANSWER_TOKENS = {card.id: card.max_answer_tokens for card in _MODEL_CARDS}
IDENTITY = {card.id: dict(card.identity) for card in _MODEL_CARDS if card.identity}
MIN_AGENT_SLOTS = {card.id: card.min_slots for card in _MODEL_CARDS if card.min_slots}
QWEN38_SHA256 = str(IDENTITY[QWEN38_MODEL]["model_sha256"])
QWEN4_SHA256 = str(IDENTITY[QWEN4_MODEL]["model_sha256"])
QWEN4_ENGRAM_SHA256 = str(IDENTITY[QWEN4_MODEL]["engram_sha256"])

#: The first Qwen4 `helper_revision` with that limit; older ones stop here.
LONG_ANSWER_REVISION = 2
#: The first one whose `poll` says what was written so far.
STREAM_REVISION = 4
#: The first one that takes a conversation as separate turns.
TURNS_REVISION = 5
#: The first one that reads the start of a turn early, and waits for new words itself.
READ_AHEAD_REVISION = 7
OLDER_HELPER_ANSWER_TOKENS = 1024
T = TypeVar("T", bound=BaseModel)

# WebSocket debug logs include the credential-bearing request path. This
# connection gets its own disabled logger, rather than changing global logs.
_TRANSPORT_LOG = logging.Logger("jobrunner.kaggle.transport")
_TRANSPORT_LOG.disabled = True


@cache
def session_tls() -> ssl.SSLContext:
    """Trust certifi's roots only, whatever the environment says.

    Python's default context reads SSL_CERT_FILE, and an IDE agent points that
    at its own proxy's CA: every check then failed as "unreachable" and a new
    link was never saved. The session URL is a credential, so nothing inherited
    from the environment chooses whom it is trusted to.
    """
    return ssl.create_default_context(cafile=certifi.where())


class SessionConnection(WebSocketConnect):
    """Direct, on session_tls(); an expired notebook fails, never redirects."""

    def __init__(self, uri: str, **kwargs: Any) -> None:
        super().__init__(uri, proxy=None, ssl=session_tls(), **kwargs)

    def process_redirect(self, exc: Exception) -> Exception:
        return exc


class Connection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    server_url: SecretStr
    kernel_id: UUID

    def socket_url(self) -> str:
        url = self.server_url.get_secret_value().rstrip("/")
        if not re.fullmatch(
            r"https://kkb-production\.jupyter-proxy\.kaggle\.net/k/[0-9]+/"
            r"[A-Za-z0-9_.-]+/proxy",
            url,
        ):
            raise LLMError("Use the full Kaggle VSCode Compatible URL for the running session.")
        return url.replace("https://", "wss://", 1) + f"/api/kernels/{self.kernel_id}/channels"


def read_connection(path: Path) -> Connection:
    """Read only an owner-private regular file; refuse symlinks and bad input."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW)) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise LLMError("Kaggle connection must be an owner-owned regular file.")
            if info.st_mode & 0o077:
                raise LLMError("Kaggle connection file must have permissions 0600.")
            connection = Connection.model_validate_json(stream.read(65537))
        connection.socket_url()
        return connection
    except LLMError:
        raise
    except Exception:
        raise LLMError(
            "Kaggle connection is missing or invalid. Run scripts/configure_kaggle.py "
            "with the running notebook's VSCode Compatible URL and kernel ID."
        ) from None


State = Literal[
    "unconfigured",
    "unreachable",
    "expired",
    "kernel_missing",
    "helper_missing",
    "helper_outdated",
    "model_not_ready",
    "ready",
    "select_kernel",
]

DETAILS: dict[str, str] = {
    "unconfigured": (
        "Kaggle is not connected to Jobrunner. Paste the current VSCode Compatible URL here."
    ),
    "unreachable": (
        "Jobrunner cannot reach the saved Kaggle session. Check the notebook and "
        "reconnect here; IDE connectivity is separate."
    ),
    "expired": (
        "Kaggle session expired or is unavailable. Reconnect here, or run "
        "scripts.configure_kaggle with the current session URL."
    ),
    "kernel_missing": (
        "The saved kernel is no longer active in this Kaggle session. Reconnect here to "
        "select the current kernel, or run `make kaggle-setup`."
    ),
    "helper_missing": (
        "Kaggle kernel is reachable, but the Jobrunner helper is not loaded. Run the "
        "model and helper cell in this kernel, or run `make kaggle-setup`."
    ),
    "helper_outdated": (
        "Kaggle kernel is reachable, but its helper cannot verify readiness. Run the "
        "current Jobrunner helper cell again, or run `make kaggle-setup`."
    ),
    "model_not_ready": (
        "Kaggle is connected, but the chosen model is not ready. Choose it in the dashboard "
        "and click Load Kaggle model. Jobrunner never switches models by itself."
    ),
    "ready": "A supported Kaggle GPU model and its Jobrunner helper are ready.",
    "select_kernel": (
        "Several kernels are active. Select the kernel where you loaded the model and helper."
    ),
}


class KaggleKernelOption(BaseModel):
    """Human-readable readiness alongside the opaque kernel identifier."""

    id: UUID
    label: str
    state: State
    model: str | None = None


class KaggleStatus(BaseModel):
    """Public connection state, never its credential-bearing server URL."""

    state: State
    detail: str
    kernel_id: UUID | None = None
    kernels: list[UUID] = Field(default_factory=list)
    kernel_options: list[KaggleKernelOption] = Field(default_factory=list)
    model: str | None = None
    context_tokens: int | None = None
    agent_slots: int = 0
    helper_revision: int | None = None


def not_ready_detail(model: str) -> str:
    """Names the chosen model, so a loaded other one is never read as an answer."""
    label = MODEL_LABELS.get(model, "the chosen model")
    load = "Click Load Kaggle model in the dashboard"
    if model == QWEN38_MODEL:
        load += " or run `make kaggle-setup`"
    return (
        f"Kaggle is connected, but {label}, the model chosen in the dashboard, is not ready. "
        f"{load}. Jobrunner never switches to another model by itself."
    )


def _matches_identity(row: dict[str, Any], model: str) -> bool:
    return all(
        type(row.get(name)) is type(expected) and row.get(name) == expected
        for name, expected in IDENTITY.get(model, {}).items()
    )


def _queue_slots(row: dict[str, Any], model: str) -> int:
    """Usable submit-and-poll slots; 0 means the helper is called directly."""
    slots = row.get("agent_slots")
    minimum = MIN_AGENT_SLOTS.get(model)
    return slots if type(slots) is int and minimum is not None and slots >= minimum else 0


def _is_ready(row: dict[str, Any]) -> bool:
    """A helper's own report, checked against what this checkout pinned for it."""
    model = row.get("model")
    return (
        row.get("state") == "ready"
        and isinstance(model, str)
        and model in HELPERS
        and row.get("helper", "jobrunner_complete") == HELPERS[model]
        and type(row.get("protocol")) is int
        and row["protocol"] == 1
        and type(row.get("context_tokens")) is int
        and row["context_tokens"] == CONTEXT_TOKENS[model]
        and _matches_identity(row, model)
        # A direct call holds the kernel's shell thread for a whole answer,
        # so Qwen4's helper is only ever used through its queue.
        and (model != QWEN4_MODEL or _queue_slots(row, model) > 0)
    )


class HelperOutdated(LLMError):
    """The notebook's helper is older than this request needs; nothing was sent."""


class RequestTimeout(LLMError):
    """No answer in the time allowed; the request was cancelled in the notebook."""

    def __init__(self) -> None:
        super().__init__("The Kaggle inference request exceeded its time limit.")


class ConnectionFailure(LLMError):
    def __init__(self, state: State) -> None:
        self.state = state
        super().__init__(DETAILS[state])


def connection_path() -> Path:
    """CLI and API share one file even when launched from different directories."""
    from packages.core.config import ENV_FILE_VARIABLE, get_settings, settings_env_file

    path = get_settings().kaggle_connection_file.expanduser()
    root = (
        settings_env_file().parent
        if os.environ.get(ENV_FILE_VARIABLE, "").strip()
        else Path(__file__).resolve().parents[2]
    )
    return path if path.is_absolute() else root / path


HEALTH_EXPRESSION = (
    "__import__('json').dumps({'helpers': ["
    "dict(globals()[name].jobrunner_health(), helper=name) "
    "if callable(getattr(globals()[name], 'jobrunner_health', None)) "
    "else {'state': 'helper_outdated', 'helper': name} "
    f"for name in {tuple(HELPERS.values())!r} if callable(globals().get(name))]}})"
)


class KaggleProvider:
    """Explicit remote provider; no prompt is sent until readiness is verified."""

    name = "kaggle"
    model: str
    REQUEST_TIMEOUT_S = 300.0
    REWRITE_CONCURRENCY = 3
    #: The longest wait between two looks at an answer. The first waits are short.
    POLL_INTERVAL_S = 0.5
    FIRST_POLL_S = 0.05
    #: How long the notebook waits for a conversation's next words before it answers a look.
    LOOK_WAIT_S = 0.1
    #: How long a verified model is trusted on one connection.
    READY_FOR_S = 30.0

    def __init__(
        self,
        *,
        connection_file: Path | None = None,
        connection: Connection | None = None,
        model: str | None = None,
        audit_task: str | None = None,
    ) -> None:
        if model is None:
            from packages.llm.kaggle_choice import read_choice

            model = read_choice()
        if model not in HELPERS:
            raise LLMError("Unsupported Kaggle model.")
        self.connection = connection or read_connection(connection_file or connection_path())
        self.connection.socket_url()
        #: Named before the first call: a stored résumé's key asks (`tailor/cache.py`).
        self.model = model
        self._audit_task = audit_task
        self._helper: str | None = None
        self._link: KernelLink | None = None
        self._ready: tuple[float, KaggleStatus] | None = None
        self._usage: ContextVar[dict[str, int] | None] = ContextVar("kaggle_usage", default=None)

    @property
    def last_usage(self) -> dict[str, int]:
        return self._usage.get() or {}

    async def _exchange(
        self, expression: str, *, timeout: float, max_size: int = 1024 * 1024
    ) -> dict[str, Any]:
        message_id = uuid4().hex
        request = {
            "header": {
                "msg_id": message_id,
                "username": "jobrunner",
                "session": uuid4().hex,
                "msg_type": "execute_request",
                "version": "5.3",
                "date": datetime.now(UTC).isoformat(),
            },
            "parent_header": {},
            "metadata": {},
            "channel": "shell",
            "buffers": [],
            "content": {
                "code": "",
                "silent": True,
                "store_history": False,
                "allow_stdin": False,
                "stop_on_error": True,
                "user_expressions": {"jobrunner": expression},
            },
        }
        link = self._link or self._new_link(max_size)
        try:
            async with asyncio.timeout(timeout):
                content = await link.ask(message_id, json.dumps(request))
            item = content["user_expressions"]["jobrunner"]
            if item["status"] != "ok":
                raise LLMError(DETAILS["helper_missing"])
            result = json.loads(ast.literal_eval(item["data"]["text/plain"]))
            if not isinstance(result, dict):
                raise LLMError(DETAILS["helper_outdated"])
            return result
        except LLMError:
            raise
        except TimeoutError:
            # To the link a time limit is a cancel, which it takes for a dropped question.
            await link.close()
            raise ConnectionFailure("unreachable") from None
        except InvalidStatus as exc:
            state: State = (
                "expired" if exc.response.status_code in {401, 403, 404} else "unreachable"
            )
            raise ConnectionFailure(state) from None
        except Exception:
            # Handshake exceptions can contain the private URL and headers.
            raise ConnectionFailure("unreachable") from None
        finally:
            if link is not self._link:
                await link.close()

    def _new_link(self, max_size: int) -> KernelLink:
        return KernelLink(
            lambda: SessionConnection(
                self.connection.socket_url(),
                logger=_TRANSPORT_LOG,
                open_timeout=20,
                max_size=max_size,
            )
        )

    @asynccontextmanager
    async def connected(self, *, max_size: int = 1024 * 1024) -> AsyncIterator[Self]:
        """This provider on one kept connection, for one request or a whole conversation.

        The model is verified on the first request and again every `READY_FOR_S`.
        """
        if self._link is not None:
            yield self
            return
        kept = copy(self)
        link = kept._link = self._new_link(max_size)
        try:
            yield kept
        finally:
            await link.close()

    async def _verified(self) -> KaggleStatus:
        """Readiness from this connection's last check, or a new one."""
        if self._link is not None and self._ready is not None:
            checked_at, status = self._ready
            if monotonic() - checked_at < self.READY_FOR_S:
                return status
        status = await self.health()
        self._ready = (monotonic(), status) if status.state == "ready" else None
        return status

    async def recheck(self) -> None:
        """Verify the model now, so a later request on this connection need not wait."""
        self._ready = None
        await self._verified()

    async def health(self) -> KaggleStatus:
        try:
            result = await self._exchange(HEALTH_EXPRESSION, timeout=20)
        except ConnectionFailure as exc:
            return KaggleStatus(state=exc.state, detail=DETAILS[exc.state])
        except LLMError:
            return KaggleStatus(state="helper_outdated", detail=DETAILS["helper_outdated"])
        # Flat reports remain accepted for the original protocol-1 8B helper.
        reports = result.get("helpers", [result])
        if not isinstance(reports, list) or not all(isinstance(row, dict) for row in reports):
            reports = [{"state": "helper_outdated"}]
        ready = {row["model"]: row for row in reports if _is_ready(row)}
        chosen = self.model
        if chosen in ready:
            self._helper = HELPERS[chosen]
            revision = ready[chosen].get("helper_revision")
            return KaggleStatus(
                state="ready",
                detail=f"{MODEL_LABELS[chosen]} on Kaggle GPU and its helper are ready.",
                kernel_id=self.connection.kernel_id,
                model=chosen,
                context_tokens=CONTEXT_TOKENS[chosen],
                agent_slots=_queue_slots(ready[chosen], chosen),
                helper_revision=revision if type(revision) is int else None,
            )
        states = {row.get("state") for row in reports if isinstance(row.get("state"), str)}
        state: State = (
            "helper_missing"
            if not reports or states == {"helper_missing"}
            else "helper_outdated"
            if states == {"helper_outdated"}
            else "model_not_ready"
        )
        return KaggleStatus(
            state=state,
            detail=not_ready_detail(chosen)
            if state == "model_not_ready" and chosen in LOADABLE
            else DETAILS[state],
            kernel_id=self.connection.kernel_id,
        )

    async def metrics(self) -> KaggleMetrics | None:
        """Sample the saved kernel without sending a prompt or starting work."""
        model = self.model
        if model not in LOADABLE:
            return None
        try:
            result = await self._exchange(metrics_expression(HELPERS[model]), timeout=5)
            return KaggleMetrics.model_validate(
                {
                    **result,
                    "model": model,
                    "shared_context": model == QWEN4_MODEL,
                    "sampled_at": datetime.now(UTC),
                }
            )
        except (LLMError, ValidationError):
            return None

    async def _complete_with_agents(
        self, payload: str, *, max_size: int = 1024 * 1024
    ) -> dict[str, Any]:
        async with self.connected(max_size=max_size) as kernel:
            looks = [look async for look in kernel._progress(payload, max_size=max_size)]
            return looks[-1]

    async def _progress(
        self,
        payload: str,
        *,
        max_size: int = 1024 * 1024,
        is_streamed: bool = False,
        look_wait: float = 0.0,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Submit, then each look at the answer until the last, which is not `pending`.

        With `look_wait` the notebook does the waiting between two looks.
        """
        key = str(uuid4())
        is_finished = has_failed = False
        seen, started = 0, monotonic()

        def left() -> float:
            # Checked here and not with `asyncio.timeout`, which would cancel
            # whoever reads this generator while it is waiting at a `yield`.
            remaining = self.REQUEST_TIMEOUT_S - (monotonic() - started)
            if remaining <= 0:
                raise RequestTimeout
            return min(20.0, remaining)

        try:
            result = await self._exchange(
                f"{self._helper}.submit({key!r}, {payload!r})", timeout=left()
            )
            while result.get("status") == "pending":
                seen += len(result.get("written") or "")
                yield result
                wait = self.FIRST_POLL_S
                if not is_streamed:
                    wait += (monotonic() - started) / 10
                if not look_wait:
                    await asyncio.sleep(min(self.POLL_INTERVAL_S, wait))
                look = f"{key!r}, {seen}" if is_streamed else repr(key)
                if look_wait:
                    look += f", {look_wait}"
                try:
                    result = await self._exchange(
                        f"{self._helper}.poll({look})", timeout=left(), max_size=max_size
                    )
                    has_failed = False
                except ConnectionFailure as exc:
                    left()
                    # A kept connection can be closed under us: look once more, on a new one.
                    if has_failed or exc.state != "unreachable":
                        raise
                    has_failed, result = True, {"status": "pending"}
            is_finished = True
            yield result
        except Exception:
            self._ready = None
            raise
        finally:
            if not is_finished:
                with suppress(LLMError):
                    await self._exchange(f"{self._helper}.cancel({key!r})", timeout=2)

    async def complete(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int = 1024,
        temperature: float = DEFAULT_TEMPERATURE,
    ) -> str:
        self._usage.set(None)
        async with self.connected() as kernel:
            payload, health = await kernel._request(system, user, max_tokens, temperature)
            started = monotonic()
            result = await kernel._whole(payload, health)
            return kernel._answer(result, user=user, started=started, first_token_at=None)

    async def _whole(self, payload: str, health: KaggleStatus) -> dict[str, Any]:
        if health.agent_slots:
            return await self._complete_with_agents(payload)
        return await self._exchange(f"{self._helper}({payload!r})", timeout=self.REQUEST_TIMEOUT_S)

    async def stream(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int = 1024,
        temperature: float = DEFAULT_TEMPERATURE,
        turns: Sequence[str] | None = None,
    ) -> AsyncGenerator[str, None]:
        """The answer as Qwen4 writes it; whole from a helper that cannot say it that way.

        `turns` follow `user`: the model's reply, then what was said to it, and so on.
        A reply sent back exactly as it was written is not read again. An empty list
        says a conversation begins here, and the notebook keeps a place for it.
        """
        self._usage.set(None)
        async with self.connected() as kernel:
            payload, health = await kernel._request(system, user, max_tokens, temperature, turns)
            started = monotonic()
            if (health.helper_revision or 0) < STREAM_REVISION:
                result = await kernel._whole(payload, health)
                yield kernel._answer(result, user=user, started=started, first_token_at=None)
                return
            first_token_at: float | None = None
            written, shown = "", 0
            is_waiting = turns is not None and (health.helper_revision or 0) >= READ_AHEAD_REVISION
            looks = kernel._progress(
                payload, is_streamed=True, look_wait=self.LOOK_WAIT_S if is_waiting else 0.0
            )
            try:
                async for result in looks:
                    if result.get("status") != "pending":
                        text = kernel._answer(
                            result, user=user, started=started, first_token_at=first_token_at
                        )
                    else:
                        written += result.get("written") or ""
                        text = written.strip()
                    if len(text) > shown:
                        first_token_at = first_token_at or monotonic()
                        yield text[shown:]
                        shown = len(text)
            finally:
                await looks.aclose()

    async def read_ahead(self, system: str, user: str, turns: Sequence[str]) -> None:
        """Lets Qwen4 read how the next turn begins, before the rest of it is known.

        Nothing is written and nothing is waited for. An older notebook skips it.
        """
        async with self.connected() as kernel:
            health = await kernel._verified()
            if (health.helper_revision or 0) < READ_AHEAD_REVISION:
                return
            payload, _ = await kernel._request(system, user, 1, 0.0, turns)
            await kernel._exchange(f"{kernel._helper}.read_ahead({payload!r})", timeout=5)

    async def _request(
        self,
        system: str,
        user: str,
        max_tokens: int,
        temperature: float,
        turns: Sequence[str] | None = None,
    ) -> tuple[str, KaggleStatus]:
        """The payload for a verified model, recorded as leaving this machine."""
        out_of_range = "Kaggle answer budget or temperature is outside the supported range."
        if not 1 <= max_tokens <= max(MAX_ANSWER_TOKENS.values()) or not 0 <= temperature <= 2:
            raise LLMError(out_of_range)
        prompt = identify(system)
        task = self._audit_task or (prompt.task if prompt else None)
        job = admission.TASK_JOBS.get(task) if task is not None else None
        if job is not None:
            admission.require(self.model, job)
        health = await self._verified()
        if health.state != "ready":
            raise LLMError(health.detail) from None
        assert self._helper in HELPERS.values()
        if max_tokens > MAX_ANSWER_TOKENS[self.model]:
            raise LLMError(out_of_range)
        if (
            self.model == QWEN4_MODEL
            and max_tokens > OLDER_HELPER_ANSWER_TOKENS
            and (health.helper_revision or 0) < LONG_ANSWER_REVISION
        ):
            raise HelperOutdated("The Qwen4 helper in the notebook is older than this request.")
        if turns and (self.model != QWEN4_MODEL or (health.helper_revision or 0) < TURNS_REVISION):
            raise HelperOutdated("This notebook cannot take a conversation as separate turns.")
        role = "resume" if task == "tailor_resume" else "assistant"
        payload = json.dumps(
            dict(
                model=self.model,
                system=system,
                user=user,
                max_tokens=max_tokens,
                temperature=temperature,
                **({"role": role} if health.agent_slots else {}),
                **({} if turns is None else {"turns": list(turns)}),
            )
        )
        record(
            self.name,
            system,
            "\n".join((user, *(turns or ()))),
            model=self.model,
            task=self._audit_task,
        )
        return payload, health

    def _answer(
        self, result: dict[str, Any], *, user: str, started: float, first_token_at: float | None
    ) -> str:
        """The finished answer and its measurements, or why there is none."""
        finished = monotonic()
        if result.get("model") != self.model:
            raise LLMError("The Kaggle model changed during this request. Check the connection.")
        if result.get("status") == "too_long":
            raise PromptTooLong(
                f"Kaggle's {CONTEXT_TOKENS[self.model]}-token context cannot fit the prompt "
                "and answer."
            )
        if result.get("status") == "truncated":
            raise AnswerCutOff("The Kaggle model's answer was cut off at its token limit.")
        if result.get("status") in {"busy", "capacity", "expired"}:
            raise LLMError(
                "The Kaggle inference queue has no available capacity. Try again shortly."
            )
        text = result.get("text")
        if result.get("status") != "ok" or not isinstance(text, str) or not text.strip():
            raise LLMError(
                "The loaded Kaggle model returned no usable answer. Check its helper cell."
            )
        self._usage.set(
            {
                name: result[name]
                for name in (
                    "prompt_tokens",
                    "completion_tokens",
                    "context_tokens",
                    "queue_ms",
                    "generation_ms",
                )
                if type(result.get(name)) is int and result[name] >= 0
            }
        )
        # Known only for a streamed answer.
        timing.note_kaggle(
            self.last_usage,
            started=started,
            first_token_at=first_token_at,
            finished=finished,
            model=self.model,
            user=user,
            context_limit=CONTEXT_TOKENS[self.model],
        )
        return text.strip()

    async def complete_json(self, system: str, user: str, schema: type[T]) -> T:
        raise LLMError("Kaggle is available for dashboard chat only, not structured tasks.")
