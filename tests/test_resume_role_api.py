"""The owner names the role a base résumé is for, and an edit keeps it.

`pick_resume` prefers a base whose role is the posting's (`roles.canonical` of
its title). The role is one of the role table's, so a label the picker could
never match is refused rather than stored.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient

from packages.core.models import Posting, Resume
from packages.core.storage import LocalStorage, set_storage
from tests.test_resume_edit import _uploaded

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _storage(tmp_path):
    set_storage(LocalStorage(tmp_path / "storage"))
    yield
    set_storage(None)


async def test_a_role_is_set_and_cleared(client: AsyncClient) -> None:
    _, resume_id = await _uploaded(client)

    labelled = await client.put(f"/resumes/{resume_id}/role", json={"role": "backend_engineer"})
    assert labelled.status_code == 200, labelled.text
    assert labelled.json()["role"] == "backend_engineer"

    cleared = await client.put(f"/resumes/{resume_id}/role", json={"role": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["role"] is None


async def test_an_alias_is_read_as_its_role(client: AsyncClient) -> None:
    _, resume_id = await _uploaded(client)

    labelled = await client.put(f"/resumes/{resume_id}/role", json={"role": "Data Engineer"})

    assert labelled.status_code == 200, labelled.text
    assert labelled.json()["role"] == "data_engineer"


async def test_a_role_the_table_does_not_know_is_refused(client: AsyncClient) -> None:
    _, resume_id = await _uploaded(client)

    refused = await client.put(f"/resumes/{resume_id}/role", json={"role": "astronaut"})

    assert refused.status_code == 400
    error = refused.json()["error"]
    assert error["code"] == "invalid_request"
    assert "backend_engineer" in error["message"]


async def test_an_edit_keeps_the_role(client: AsyncClient) -> None:
    _, resume_id = await _uploaded(client)
    await client.put(f"/resumes/{resume_id}/role", json={"role": "backend_engineer"})

    edited = await client.post(
        f"/resumes/{resume_id}/edit",
        json={
            "contact": {"name": "Jane Doe", "email": "jane@example.com"},
            "sections": {"experience": ["Built the billing service in Python and Go."]},
        },
    )

    assert edited.status_code == 201, edited.text
    assert edited.json()["role"] == "backend_engineer"


async def test_a_tailored_resume_takes_no_role(
    client: AsyncClient, committing_sessionmaker
) -> None:
    """It is never a base, so a role on it would read as routing that cannot happen."""
    candidate_id, _ = await _uploaded(client)
    async with committing_sessionmaker() as session:
        posting = Posting(url=f"https://x.test/p/{uuid.uuid4().hex[:8]}", description_raw="x")
        session.add(posting)
        await session.flush()
        tailored = Resume(
            candidate_id=uuid.UUID(candidate_id),
            version=99,
            storage_ref=f"resumes/{candidate_id}/v99/resume.pdf",
            tailored_for_posting_id=posting.id,
        )
        session.add(tailored)
        await session.commit()
        tailored_id = tailored.id

    refused = await client.put(f"/resumes/{tailored_id}/role", json={"role": "backend_engineer"})

    assert refused.status_code == 400
    assert "tailored" in refused.json()["error"]["message"]
