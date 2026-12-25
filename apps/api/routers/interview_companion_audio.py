"""The Interview Companion's sound: PCM in, words out, nothing kept.

The chunks come from the page that captured the tab, on this machine (the app's
localhost guard), and only for a session that is active. Limits and failures
are the live interview's (`interview_live_audio`). No route here asks or
answers a question: the words go back to the page's question box.
"""

from __future__ import annotations

import uuid
from typing import Annotated
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, Query, Request, status

from apps.api.errors import ApiError
from apps.api.routers.interview_companion import RegistryDep, require_active
from apps.api.routers.interview_live_audio import PCM_BODY, read_pcm, transcribe
from packages.core.enums import ErrorCode
from packages.interview.companion.contracts import HeardWords, SpeechStatus
from packages.interview.companion.hearing import Hearing
from packages.interview.companion.registry import Registry
from packages.interview.live.speech import SpeechDecodeError

router = APIRouter(
    prefix="/interview/companion/sessions/{session_id}/audio",
    tags=["interview-companion"],
    dependencies=[Depends(require_active)],
)

_HEARING: WeakKeyDictionary[Registry, Hearing] = WeakKeyDictionary()


def get_hearing(registry: RegistryDep) -> Hearing:
    """The registry's one `Hearing`, made and registered for releases on first use."""
    found = _HEARING.get(registry)
    if found is None:
        found = _HEARING[registry] = Hearing()
        registry.on_release(found.release)
    return found


HearingDep = Annotated[Hearing, Depends(get_hearing)]


@router.get("")
async def speech_status(hearing: HearingDep) -> SpeechStatus:
    """Whether this Mac can hear a call at all. Loads and downloads nothing."""
    return await hearing.status()


@router.post("/load", status_code=status.HTTP_204_NO_CONTENT)
async def load_speech(hearing: HearingDep) -> None:
    """Load the model while the owner is choosing a tab, so the first words are not late."""
    try:
        await hearing.load()
    except SpeechDecodeError as exc:
        raise ApiError(ErrorCode.INTERNAL_ERROR, str(exc)) from None


@router.put("/{utterance_id}", openapi_extra=PCM_BODY)
async def hear(
    request: Request,
    session_id: uuid.UUID,
    utterance_id: uuid.UUID,
    seq: Annotated[int, Query(ge=0)],
    registry: RegistryDep,
    hearing: HearingDep,
) -> HeardWords:
    pcm = await read_pcm(request)
    # The session may have stopped while the body was arriving.
    await require_active(session_id, registry)
    hearing.admit(session_id, utterance_id)
    heard = await transcribe(hearing.transcriber, session_id, utterance_id, seq, pcm)
    return HeardWords(seq=heard.seq, text=heard.text)


@router.delete("/{utterance_id}", status_code=status.HTTP_204_NO_CONTENT)
async def discard(session_id: uuid.UUID, utterance_id: uuid.UUID, hearing: HearingDep) -> None:
    await hearing.discard(session_id, utterance_id)
