"""Local-only Kaggle reconnect, model choice and live readiness; no credentials in responses."""

from __future__ import annotations

import asyncio
import logging
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, SecretStr, field_validator

from apps.api.errors import ApiError
from packages.core.enums import ErrorCode
from packages.llm import admission, kaggle_choice, kaggle_connection, kaggle_setup
from packages.llm.admission import Verdict
from packages.llm.entry_test import Job, run_entry_test
from packages.llm.kaggle import (
    CONTEXT_TOKENS,
    DEFAULT_MODEL,
    DETAILS,
    LOADABLE,
    MODEL_LABELS,
    QWEN4_MODEL,
    Connection,
    ConnectionFailure,
    KaggleProvider,
    KaggleStatus,
    connection_path,
    read_connection,
)
from packages.llm.kaggle_metrics import KaggleMetrics
from packages.llm.kaggle_qwen27 import DATASET_REQUIRED, DatasetNotConfigured
from packages.llm.provider import LLMError

router = APIRouter(prefix="/chat/kaggle", tags=["chat"])
_log = logging.getLogger(__name__)


class SetupStatus(BaseModel):
    running: bool = False
    detail: str = ""
    connection: KaggleStatus | None = None
    error: str | None = None


_setup_status = SetupStatus()
_setup_task: asyncio.Task[None] | None = None


def _could_not_load(model: str) -> str:
    """Fixed text: transport and validation exceptions may contain the saved credential."""
    need = (
        "Internet is on in the notebook (its files come from Hugging Face)"
        if model == QWEN4_MODEL
        else "the saved 27B model dataset is available"
    )
    return (
        f"Could not load {MODEL_LABELS[model]}. Check that two T4 GPUs are enabled and "
        f"{need}, then retry. Jobrunner did not switch to another model."
    )


async def _load_helper(saved: Connection, model: str) -> None:
    global _setup_status
    loop = asyncio.get_running_loop()
    destination = connection_path()

    def progress(line: str) -> None:
        # Only fixed setup messages reach the dashboard, never kernel output.
        if not line.startswith("  "):
            loop.call_soon_threadsafe(update_progress, line)

    def update_progress(line: str) -> None:
        global _setup_status
        _setup_status = SetupStatus(running=True, detail=line)

    async def prepare() -> tuple[KaggleProvider, KaggleStatus]:
        await kaggle_setup.setup(
            kaggle_setup.Session(saved.server_url), saved, destination, say=progress, model=model
        )
        provider = KaggleProvider(connection=read_connection(destination), model=model)
        return provider, await provider.health()

    try:
        # Session HTTP calls are synchronous. Keep setup off the API event loop
        # and independent of the browser request/proxy timeout.
        provider, status = await asyncio.to_thread(lambda: asyncio.run(prepare()))
        if status.state == "ready" and admission.load_report(model) is None:
            update_progress("Testing the model…")
            report = None
            try:
                report = await run_entry_test(provider)
            except Exception:
                _log.warning("Could not complete the Kaggle entry test for %s.", model)
            status = await provider.health()
            if status.state != "ready":
                raise ConnectionFailure(status.state)
            if report is not None and report.model == model:
                try:
                    admission.save_report(report)
                except Exception:
                    _log.warning("Could not save the Kaggle entry test for %s.", model)
        _setup_status = SetupStatus(detail=status.detail, connection=status)
    except ConnectionFailure as exc:
        _setup_status = SetupStatus(error=DETAILS[exc.state])
    except DatasetNotConfigured:
        # Whitelist the fixed recovery text, never arbitrary setup/kernel output.
        _setup_status = SetupStatus(error=DATASET_REQUIRED)
    except kaggle_setup.SetupRefused as exc:
        _setup_status = SetupStatus(error=str(exc))
    except Exception:
        _setup_status = SetupStatus(error=_could_not_load(model))


class ModelOption(BaseModel):
    id: str
    label: str
    context_tokens: int
    verdicts: dict[Job, Verdict]


class ModelChoices(BaseModel):
    """What the dashboard can load, and the one Kaggle calls answer with now."""

    chosen: str
    #: Asked for when nothing is saved, and marked so in the dashboard.
    default: str
    models: list[ModelOption]


class SetupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str | None = None

    @field_validator("model")
    @classmethod
    def loadable(cls, value: str | None) -> str | None:
        if value is not None and value not in LOADABLE:
            raise ValueError("Choose a model the dashboard can load")
        return value


@router.get("/models", response_model=ModelChoices)
async def kaggle_models() -> ModelChoices:
    return ModelChoices(
        chosen=kaggle_choice.read_choice(),
        default=DEFAULT_MODEL,
        models=[
            ModelOption(
                id=model,
                label=MODEL_LABELS[model],
                context_tokens=CONTEXT_TOKENS[model],
                verdicts=admission.verdicts(model),
            )
            for model in LOADABLE
        ],
    )


@router.get("/setup", response_model=SetupStatus)
async def kaggle_setup_status() -> SetupStatus:
    return _setup_status


@router.post("/setup", response_model=SetupStatus, status_code=202)
async def kaggle_load_helper(body: SetupRequest | None = None) -> SetupStatus:
    """Load the requested model, or the saved choice when none is named."""
    global _setup_status, _setup_task
    if _setup_task is not None and not _setup_task.done():
        return _setup_status
    try:
        saved = read_connection(connection_path())
    except LLMError:
        raise ApiError(ErrorCode.INVALID_REQUEST, DETAILS["unconfigured"]) from None
    model = (body.model if body else None) or kaggle_choice.read_choice()
    _setup_status = SetupStatus(running=True, detail=f"Preparing {MODEL_LABELS[model]}…")
    _setup_task = asyncio.create_task(_load_helper(saved, model))
    return _setup_status


class ConnectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    server_url: SecretStr
    kernel_id: UUID | None = None

    @field_validator("server_url")
    @classmethod
    def bounded(cls, value: SecretStr) -> SecretStr:
        if not 1 <= len(value.get_secret_value()) <= 2048:
            raise ValueError("Provide the current Kaggle VSCode Compatible URL")
        return value


@router.get("/status", response_model=KaggleStatus)
async def kaggle_status() -> KaggleStatus:
    return await kaggle_connection.saved_status()


@router.get("/metrics", response_model=KaggleMetrics | None)
async def kaggle_metrics() -> KaggleMetrics | None:
    if _setup_task is not None and not _setup_task.done():
        return None
    try:
        provider = KaggleProvider(connection_file=connection_path())
    except LLMError:
        return None
    return await provider.metrics()


@router.post("/connect", response_model=KaggleStatus)
async def kaggle_connect(body: ConnectRequest) -> KaggleStatus:
    if _setup_task is not None and not _setup_task.done():
        raise ApiError(
            ErrorCode.INVALID_STATE, "Wait for Kaggle setup to finish before reconnecting."
        )
    try:
        return await kaggle_connection.connect_session(body.server_url, body.kernel_id)
    except LLMError as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from None
