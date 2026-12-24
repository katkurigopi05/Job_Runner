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
from contextlib import suppress
from contextvars import ContextVar
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from time import monotonic
from typing import Any, Literal, TypeVar
from uuid import UUID, uuid4

import certifi
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from websockets.asyncio.client import connect as WebSocketConnect
from websockets.exceptions import InvalidStatus

from packages.llm import timing
from packages.llm.audit import record
from packages.llm.kaggle_metrics import KaggleMetrics, metrics_expression
from packages.llm.prompts import identify
from packages.llm.provider import DEFAULT_TEMPERATURE, AnswerCutOff, LLMError, PromptTooLong

MODEL = "unsloth/Qwen3-8B-bnb-4bit"
QWEN38_MODEL = "unsloth/Qwen3.8-27B-GGUF:UD-Q6_K"
QWEN38_SHA256 = "c9c206812fbe4ac7b76a729e25928b63f2ae89d37f69da7a71c20aec763cd436"
#: Served by llama-server b13024 in the kernel (`scripts/kaggle_qwen4_runtime.py`).
#: Two files from Hugging Face revision 252c8a4e: the model, and the per-layer
#: n-gram table ("engram") that `-ot per_layer_token_embd=CPU` keeps in RAM.
QWEN4_MODEL = "unsloth/Qwen4-35B-A3B-GGUF:UD-IQ4_XS"
QWEN4_SHA256 = "9ac1d6d207656af457571f7acd06896f0af1a71c40cd14ea1c99d2c1d2bd1832"
QWEN4_ENGRAM_SHA256 = "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4"
HELPERS = {
    QWEN38_MODEL: "jobrunner_qwen38_complete",
    QWEN4_MODEL: "jobrunner_qwen4_complete",
    MODEL: "jobrunner_complete",
}
MODEL_LABELS = {
    QWEN38_MODEL: "Qwen3.8 27B Q6_K",
    QWEN4_MODEL: "Qwen4 35B-A3B UD-IQ4_XS",
    MODEL: "Qwen3 8B 4-bit",
}
#: What the dashboard can load. Kaggle calls answer with the one the owner
#: loaded last (`kaggle_choice`, owner's decision 2026-12-07), never another.
#: The legacy 8B protocol is available only by explicit selection.
LOADABLE = (QWEN4_MODEL, QWEN38_MODEL)
#: Asked for when the owner has saved no choice, and what `make kaggle-setup`
#: loads then (owner, 2026-12-08). On the 500-question benchmark the two answered
#: alike (399 against 397 of 500) and Qwen4 was faster (median 5.3 s against
#: 7.0 s) with more of each GPU left (4.5 / 5.1 GiB against 5.7 / 2.6);
#: `docs/evaluations/assistant-benchmark-500-results-2026-12-08.md`. 27B stays
#: one choice away in the dashboard.
DEFAULT_MODEL = QWEN4_MODEL
#: What each helper loads its model with; prompt and answer share it. 27B was
#: 4,096 until 2026-11-12, when the two T4s were measured with it loaded at
#: both sizes: 16,384 took 368 and 462 MiB more and left 5.7 and 2.6 GiB free,
#: and a 15,271-token prompt was answered in 42 s. Qwen4 was measured on
#: 2026-12-07: 16,384 took 150 MiB a GPU more than 4,096, left 4.6 and 5.2 GiB
#: free, and answered a 15,554-token prompt in 26 s. It was 32,768 on
#: 2026-12-08 (4.4 and 4.9 GiB free, a 32,589-token prompt in 30 s), and is
#: 131,072 since that evening (owner): a 130,880-token prompt returned the code
#: on its first line in 176.4 s, leaving 3,171 and 3,775 MiB free. A helper
#: reporting another size is not ready.
CONTEXT_TOKENS = {QWEN38_MODEL: 16384, QWEN4_MODEL: 131072, MODEL: 4096}
#: The longest answer each helper accepts. Qwen4's was 1,024 until 2026-12-22,
#: which cut off every Coach report. Must equal the helper's own limit.
MAX_ANSWER_TOKENS = {QWEN38_MODEL: 1024, QWEN4_MODEL: 4096, MODEL: 1024}
#: The first Qwen4 `helper_revision` with that limit; older ones stop here.
LONG_ANSWER_REVISION = 2
OLDER_HELPER_ANSWER_TOKENS = 1024
#: What a helper must report about its model, beyond name and context, before
#: a prompt is sent. Compared by type too, so `True` is not a GPU count.
IDENTITY: dict[str, dict[str, object]] = {
    QWEN38_MODEL: {"gpu_count": 2, "thinking": False, "model_sha256": QWEN38_SHA256},
    QWEN4_MODEL: {
        "gpu_count": 2,
        "thinking": False,
        "model_sha256": QWEN4_SHA256,
        "engram_sha256": QWEN4_ENGRAM_SHA256,
    },
}
#: The fewest queue slots with which a helper's submit and poll are used.
MIN_AGENT_SLOTS = {QWEN38_MODEL: 2, QWEN4_MODEL: 1}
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
    model: str | None = None
    REQUEST_TIMEOUT_S = 300.0
    REWRITE_CONCURRENCY = 3
    POLL_INTERVAL_S = 0.5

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
        self._preferred_model = model
        self._audit_task = audit_task
        self._helper: str | None = None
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
        try:
            async with asyncio.timeout(timeout):
                async with SessionConnection(
                    self.connection.socket_url(),
                    logger=_TRANSPORT_LOG,
                    open_timeout=20,
                    max_size=max_size,
                ) as socket:
                    await socket.send(json.dumps(request))
                    while True:
                        message = json.loads(await socket.recv())
                        if message.get("parent_header", {}).get("msg_id") != message_id:
                            continue
                        if (
                            message.get("msg_type", message.get("header", {}).get("msg_type"))
                            != "execute_reply"
                        ):
                            continue
                        item = message["content"]["user_expressions"]["jobrunner"]
                        if item["status"] != "ok":
                            raise LLMError(DETAILS["helper_missing"])
                        result = json.loads(ast.literal_eval(item["data"]["text/plain"]))
                        if not isinstance(result, dict):
                            raise LLMError(DETAILS["helper_outdated"])
                        return result
        except LLMError:
            raise
        except InvalidStatus as exc:
            state: State = (
                "expired" if exc.response.status_code in {401, 403, 404} else "unreachable"
            )
            raise ConnectionFailure(state) from None
        except Exception:
            # Handshake exceptions can contain the private URL and headers.
            raise ConnectionFailure("unreachable") from None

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
        chosen = self.model if self.model is not None else self._preferred_model
        if chosen is not None and chosen in ready:
            self.model = chosen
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
        model = self._preferred_model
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
        key = str(uuid4())
        terminal = False
        try:
            async with asyncio.timeout(self.REQUEST_TIMEOUT_S):
                result = await self._exchange(
                    f"{self._helper}.submit({key!r}, {payload!r})", timeout=20
                )
                while result.get("status") == "pending":
                    await asyncio.sleep(self.POLL_INTERVAL_S)
                    result = await self._exchange(
                        f"{self._helper}.poll({key!r})", timeout=20, max_size=max_size
                    )
                terminal = True
                return result
        except TimeoutError:
            raise RequestTimeout from None
        finally:
            if not terminal:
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
        out_of_range = "Kaggle answer budget or temperature is outside the supported range."
        if not 1 <= max_tokens <= max(MAX_ANSWER_TOKENS.values()) or not 0 <= temperature <= 2:
            raise LLMError(out_of_range)
        health = await self.health()
        if health.state != "ready":
            raise LLMError(health.detail) from None
        assert self.model is not None and self._helper in HELPERS.values()
        if max_tokens > MAX_ANSWER_TOKENS[self.model]:
            raise LLMError(out_of_range)
        if (
            self.model == QWEN4_MODEL
            and max_tokens > OLDER_HELPER_ANSWER_TOKENS
            and (health.helper_revision or 0) < LONG_ANSWER_REVISION
        ):
            raise HelperOutdated("The Qwen4 helper in the notebook is older than this request.")
        prompt = identify(system)
        task = self._audit_task or (prompt.task if prompt else None)
        role = "resume" if task == "tailor_resume" else "assistant"
        payload = json.dumps(
            dict(
                model=self.model,
                system=system,
                user=user,
                max_tokens=max_tokens,
                temperature=temperature,
                **({"role": role} if health.agent_slots else {}),
            )
        )
        record(self.name, system, user, model=self.model, task=self._audit_task)
        started = monotonic()
        result = (
            await self._complete_with_agents(payload)
            if health.agent_slots
            else await self._exchange(
                f"{self._helper}({payload!r})", timeout=self.REQUEST_TIMEOUT_S
            )
        )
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
        # The helper answers whole, never streamed: time to first token is unknown.
        timing.note_kaggle(
            self.last_usage,
            started=started,
            first_token_at=None,
            finished=finished,
            model=self.model,
            user=user,
            context_limit=CONTEXT_TOKENS[self.model],
        )
        return text.strip()

    async def complete_json(self, system: str, user: str, schema: type[T]) -> T:
        raise LLMError("Kaggle is available for dashboard chat only, not structured tasks.")
