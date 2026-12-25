"""Sound from the call's tab, turned into words on this Mac and then dropped.

One utterance at a time is held in memory, by the same transcriber the mock
interview uses, with the `base` model. The weights come from local files: when
they are not there, hearing fails and says so. Nothing is downloaded and no
service is asked instead.

An utterance's sound goes when the page discards it, when its session pauses,
stops or is deleted (`release`, registered with the registry), and when it
stops arriving for `IDLE_SECONDS`, which is what a lost connection looks like.
"""

from __future__ import annotations

import asyncio
import uuid
from functools import lru_cache
from typing import TYPE_CHECKING

from packages.interview.companion.contracts import SpeechStatus
from packages.interview.live import speech

if TYPE_CHECKING:
    from faster_whisper import WhisperModel

#: The multilingual model got fewer words wrong than `base.en` in our own speech test. The
#: mock interview keeps `base.en`.
SPEECH_MODEL = "base"
#: A page that is listening sends a chunk every half second.
IDLE_SECONDS = 20.0


@lru_cache(maxsize=1)
def _base_model() -> WhisperModel:
    return speech.load_model(SPEECH_MODEL)


def _installed() -> bool:
    try:
        speech.local_snapshot(SPEECH_MODEL)
    except Exception:  # no package, no files or an incomplete copy: the same answer
        return False
    return True


class Hearing:
    def __init__(self) -> None:
        self.transcriber = speech.LocalStreamingTranscriber(
            load=lambda: _base_model(), idle_seconds=IDLE_SECONDS
        )
        self._heard: dict[uuid.UUID, set[uuid.UUID]] = {}

    async def status(self) -> SpeechStatus:
        """Look for the model's files. Loads nothing."""
        return SpeechStatus(model=SPEECH_MODEL, installed=await asyncio.to_thread(_installed))

    async def load(self) -> None:
        await asyncio.to_thread(_base_model)

    def admit(self, session_id: uuid.UUID, utterance_id: uuid.UUID) -> None:
        """Remember an utterance about to be heard, so that `release` can drop it.

        Call it straight after checking that the session is active, with no
        `await` between: a session that stops later releases what is here.
        """
        self._heard.setdefault(session_id, set()).add(utterance_id)

    async def discard(self, session_id: uuid.UUID, utterance_id: uuid.UUID) -> None:
        self._heard.get(session_id, set()).discard(utterance_id)
        await asyncio.to_thread(self.transcriber.discard, session_id, utterance_id)

    async def release(self, session_id: uuid.UUID) -> None:
        """Drop everything heard in a session. A chunk still on its way is then refused."""
        for utterance_id in self._heard.pop(session_id, set()):
            await asyncio.to_thread(self.transcriber.discard, session_id, utterance_id)
