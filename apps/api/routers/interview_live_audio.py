"""Raw PCM upload and discard for an active local interview.

An upload is admitted (`interview_live_buffers.admit`) only after its body
has arrived, and only if its session did not stop meanwhile: the epoch it
read on arrival, before the active check, must still hold. A session that
stops discards every admitted answer's audio.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, Query, Request, Response
from starlette.requests import ClientDisconnect

from apps.api.errors import ApiError
from apps.api.routers import interview_live_buffers as buffers
from apps.api.routers.interview_live_failures import database_failures
from apps.api.routers.interview_live_guard import require_active_session
from packages.core.enums import ErrorCode
from packages.interview.live.contracts import (
    MAX_CHUNK_BYTES,
    AnswerClosed,
    PartialTranscript,
    StreamingTranscriber,
    get_transcriber,
)
from packages.interview.live.speech import AudioBufferError, SpeechDecodeError

log = structlog.get_logger(__name__)
#: Order matters: the database-failure mapper first, so it wraps the active
#: check, and the epoch read before the active check reads the database.
router = APIRouter(
    prefix="/interview/live",
    dependencies=[
        Depends(database_failures),
        Depends(buffers.arrival),
        Depends(require_active_session),
    ],
)
_AUDIO_PATH = "/sessions/{session_id}/answers/{answer_id}/audio"
_INVALID_PCM = "Audio must be 16-bit PCM within the chunk size limit."
#: What the OpenAPI page says an upload's body is. FastAPI cannot read it from the stream.
PCM_BODY: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
    }
}
TranscriberDep = Annotated[StreamingTranscriber, Depends(get_transcriber)]
EpochDep = Annotated[int, Depends(buffers.arrival)]


async def read_pcm(request: Request) -> bytes:
    """One chunk of 16-bit PCM, refused as soon as it passes the size limit."""
    pcm = bytearray()
    try:
        async for chunk in request.stream():
            if len(pcm) + len(chunk) > MAX_CHUNK_BYTES:
                raise ApiError(ErrorCode.INVALID_REQUEST, _INVALID_PCM)
            pcm.extend(chunk)
    except ClientDisconnect:
        raise ApiError(
            ErrorCode.INVALID_REQUEST, "Audio upload ended before the chunk arrived."
        ) from None
    if len(pcm) % 2:
        raise ApiError(ErrorCode.INVALID_REQUEST, _INVALID_PCM)
    return bytes(pcm)


async def transcribe(
    transcriber: StreamingTranscriber, session_id: UUID, answer_id: UUID, seq: int, pcm: bytes
) -> PartialTranscript:
    """Decode one chunk off the event loop. No failure carries the decoder's text."""
    try:
        return await asyncio.to_thread(transcriber.append, session_id, answer_id, seq, pcm)
    except AudioBufferError as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from exc
    except AnswerClosed:
        raise ApiError(
            ErrorCode.INVALID_STATE, "This interview answer is already closed."
        ) from None
    except SpeechDecodeError as exc:
        raise ApiError(ErrorCode.INTERNAL_ERROR, str(exc)) from None
    except Exception:
        # The ASGI server would log an unhandled traceback, including decoder text.
        log.warning(
            "live_audio_append_failed",
            answer_id=str(answer_id),
            seq=seq,
            chunk_bytes=len(pcm),
        )
        raise ApiError(
            ErrorCode.INTERNAL_ERROR, "Local speech transcription failed. Try again."
        ) from None


@router.put(_AUDIO_PATH, openapi_extra=PCM_BODY)
async def append_audio(
    request: Request,
    session_id: UUID,
    answer_id: UUID,
    seq: Annotated[int, Query(ge=0)],
    transcriber: TranscriberDep,
    epoch: EpochDep,
) -> PartialTranscript:
    pcm = await read_pcm(request)
    buffers.admit(session_id, answer_id, epoch)
    return await transcribe(transcriber, session_id, answer_id, seq, pcm)


@router.delete(_AUDIO_PATH, status_code=204)
async def discard_audio(session_id: UUID, answer_id: UUID, transcriber: TranscriberDep) -> Response:
    await asyncio.to_thread(transcriber.discard, session_id, answer_id)
    buffers.forget(session_id, answer_id)
    return Response(status_code=204)
