"""Raw PCM upload and discard for an active local interview."""

from __future__ import annotations

import asyncio
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response

from apps.api.errors import ApiError
from apps.api.routers.interview_live_guard import require_active_session
from packages.core.enums import ErrorCode
from packages.interview.live.contracts import (
    MAX_CHUNK_BYTES,
    PartialTranscript,
    StreamingTranscriber,
    get_transcriber,
)
from packages.interview.live.speech import AudioBufferError

router = APIRouter(prefix="/interview/live", dependencies=[Depends(require_active_session)])
_AUDIO_PATH = "/sessions/{session_id}/answers/{answer_id}/audio"
TranscriberDep = Annotated[StreamingTranscriber, Depends(get_transcriber)]


@router.put(
    _AUDIO_PATH,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def append_audio(
    request: Request,
    answer_id: UUID,
    seq: Annotated[int, Query(ge=0)],
    transcriber: TranscriberDep,
) -> PartialTranscript:
    pcm = await request.body()
    if len(pcm) > MAX_CHUNK_BYTES or len(pcm) % 2:
        raise ApiError(
            ErrorCode.INVALID_REQUEST, "Audio must be 16-bit PCM within the chunk size limit."
        )
    try:
        return await asyncio.to_thread(transcriber.append, answer_id, seq, pcm)
    except AudioBufferError as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from exc


@router.delete(_AUDIO_PATH, status_code=204)
async def discard_audio(answer_id: UUID, transcriber: TranscriberDep) -> Response:
    await asyncio.to_thread(transcriber.discard, answer_id)
    return Response(status_code=204)
