"""Record one invented practice via the API using the configured interviewer.

Run with python -m scripts.record_anyjob_example INPUT [--out OUTPUT].
INPUT is JSON with a pasted or title-only "job" and an ordered list of "answers".
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from typing import Annotated, Self

import httpx
from fastapi import FastAPI
from pydantic import Field, StringConstraints, model_validator

from packages.interview.anyjob.contracts import (
    MAX_ANSWER_CHARS,
    CandidateTurn,
    Frozen,
    JobChoice,
    SessionView,
)
from packages.interview.anyjob.example import (
    EXAMPLE_PATH,
    CandidateExampleTurn,
    Example,
    InterviewerExampleTurn,
)
from packages.interview.anyjob.judge import Report

SESSIONS = "/interview/any-job/sessions"
Answer = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_ANSWER_CHARS)
]


class Recording(Frozen):
    job: JobChoice
    answers: tuple[Answer, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _invented_job(self) -> Self:
        if self.job.resume_id is not None or self.job.application_id is not None:
            raise ValueError("A résumé or application ID cannot be used to record an example.")
        if self.job.posting_id is not None or self.job.mode != "interview":
            raise ValueError("Use an invented job and interview mode.")
        return self


async def record(practice: Recording) -> Example:
    from apps.api.routers.interview_anyjob import router
    from packages.core.db import get_session

    async def no_database() -> None:
        # The recorder accepts pasted and title-only choices.
        return None

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = no_database
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://recording") as client:
        started = await client.post(SESSIONS, json=practice.job.model_dump(mode="json"))
        session = SessionView.model_validate_json(started.raise_for_status().content)
        url = f"{SESSIONS}/{session.id}"
        try:
            return await _finish_practice(client, url, practice)
        finally:
            (await client.delete(url)).raise_for_status()


async def _finish_practice(client: httpx.AsyncClient, url: str, practice: Recording) -> Example:
    for seq, answer in enumerate(("", *practice.answers)):
        reply = await client.post(
            f"{url}/replies", json={"seq": seq, "revision": 0, "text": answer}
        )
        reply.raise_for_status()
        committed = await client.post(f"{url}/replies/{seq}/0/commit")
        if committed.raise_for_status().json() is None:
            raise RuntimeError(f"The interviewer did not complete turn {seq}.")

    finished = await client.post(f"{url}/finish")
    report = Report.model_validate_json(finished.raise_for_status().content)
    async with asyncio.timeout(300):
        while report.state == "judging":
            await asyncio.sleep(1)
            response = await client.get(f"{url}/report")
            report = Report.model_validate_json(response.raise_for_status().content)

    if report.state == "failed":
        raise RuntimeError(f"The practice report failed: {report.detail}")

    response = await client.get(url)
    session = SessionView.model_validate_json(response.raise_for_status().content)
    return Example(
        version=1,
        is_invented=True,
        job=session.snapshot,
        turns=tuple(
            CandidateExampleTurn(turn=turn)
            if isinstance(turn, CandidateTurn)
            else InterviewerExampleTurn(turn=turn)
            for turn in session.turns
        ),
        report=report,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, default=EXAMPLE_PATH)
    args = parser.parse_args()
    practice = Recording.model_validate_json(args.input.read_bytes())
    example = asyncio.run(record(practice))
    args.out.write_text(example.model_dump_json(indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
