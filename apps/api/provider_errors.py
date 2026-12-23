"""Safe response messages and diagnostics for model-backed API routes."""

import structlog

from apps.api.errors import STATUS_BY_CODE, ApiError
from packages.core.enums import ErrorCode
from packages.llm.audit import AuditUnavailable
from packages.llm.provider import (
    AnswerCutOff,
    LLMError,
    ModelMissing,
    ModelTimedOut,
    ModelUnreachable,
    PromptTooLong,
)
from packages.llm.quota import QuotaExceeded

log = structlog.get_logger(__name__)

PROVIDER_FAILURES = (LLMError, AuditUnavailable, QuotaExceeded)
type ProviderFailure = LLMError | AuditUnavailable | QuotaExceeded


class SelectionInsteadOfProse(LLMError):
    """The answer used the chat evidence-selection format."""


def provider_error(
    exc: ProviderFailure,
    *,
    local: bool = False,
    code: ErrorCode = ErrorCode.INTERNAL_ERROR,
) -> ApiError:
    if isinstance(exc, PromptTooLong):
        code = ErrorCode.INVALID_REQUEST
        message = "The request is too long for the model's context. Try a shorter request."
        if local:
            message += " OLLAMA_NUM_CTX sets the local model's context."
        message += " Nothing fell back to another model."
    elif isinstance(exc, AnswerCutOff):
        message = "The model's answer was cut off at its length limit. Try again, or ask for less."
    elif isinstance(exc, SelectionInsteadOfProse):
        message = "The model returned selection data instead of an answer. Ask again."
    elif isinstance(exc, QuotaExceeded):
        code = ErrorCode.RATE_LIMITED
        message = "The model's usage limit has been reached. Try again later."
    elif isinstance(exc, AuditUnavailable):
        message = "The model is unavailable because its audit record could not be written."
    elif local:
        if isinstance(exc, ModelUnreachable):
            remedy = "Start Ollama with `ollama serve`."
        elif isinstance(exc, ModelMissing):
            remedy = "Use `ollama pull` or set OLLAMA_MODEL to an installed model."
        elif isinstance(exc, ModelTimedOut):
            remedy = "Ollama did not reply in time. Ask again in a moment."
        else:
            remedy = (
                "Start Ollama with `ollama serve`, or use `ollama pull` for the configured model."
            )
        message = f"The local model is not answering. {remedy} Nothing was sent anywhere else."
    elif isinstance(exc, ModelUnreachable | ModelMissing | ModelTimedOut):
        message = "The requested model is unavailable. Try again later."
    else:
        message = "The model provider could not complete the request. Try again."
    if not local and not isinstance(exc, PromptTooLong):
        # No fallback in either direction (§14): say so, as the old messages did.
        message += " Nothing fell back to another model."
    log.warning("model_request_failed", error=type(exc).__name__, status=STATUS_BY_CODE[code])
    return ApiError(code, message)
