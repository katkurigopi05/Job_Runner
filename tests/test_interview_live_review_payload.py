"""Review 59 (brief 63): the notebook receives exactly the prompt the owner approved.

codex-2's repros: A, the 4,000-character cut leaving "Robin" of "Robinhood",
which the wrapper then masked; B, a contact added after the approval check,
which the wrapper then masked. The preview now builds the prompt the wrapper
leaves unchanged, and the wrapper runs in check mode: it refuses instead of
rewriting. Every test uses the real privacy wrapper around a scripted
notebook; nothing reaches a model.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient

from packages.core.models import Candidate, User
from packages.interview.live import engine, review
from packages.llm import privacy
from tests.interview_live_review_support import (
    DEPTH,
    QUESTION,
    approve,
    finished,
    model_reply,
    review_app,
    ticked,
)
from tests.interview_live_support import BASE, ScriptedProvider, open_live

CONTACT = "Robin Example"
ADDED = "Auburn Juniper"
#: "Robin" sits at 3,995-3,999, so the cut at 4,000 falls inside "Robinhood".
SPLIT_BY_THE_CUT = "word " * 799 + "Robinhood is a broker, not a person."


class Contacts:
    """The contact dictionary every read sees, changeable mid-request."""

    def __init__(self, *names: str) -> None:
        self.names = list(names)
        self.reads = 0

    async def __call__(self) -> privacy.Identifiers:
        self.reads += 1
        return privacy.Identifiers(names=tuple(self.names))


@pytest.fixture
def contacts(monkeypatch: pytest.MonkeyPatch) -> Contacts:
    found = Contacts(CONTACT)
    monkeypatch.setattr(privacy, "load_identifiers", found)
    return found


@pytest_asyncio.fixture
async def review_client(monkeypatch, contacts) -> AsyncIterator[tuple[AsyncClient, Any, str]]:
    async with review_app(monkeypatch) as opened:
        yield opened


def _stable(identifiers: privacy.Identifiers, question: str | None, answer: str) -> bool:
    """What the wrapper's check asks: would its masking leave the prompt unchanged?"""
    prompt = review.user_prompt(question, answer)
    return privacy.Redactor(identifiers).mask(prompt) == prompt


# --------------------------------------------------------------------------
# The payload builder
# --------------------------------------------------------------------------


IDS = privacy.Identifiers(names=(CONTACT,), emails=("robin@example.net",))


@pytest.mark.parametrize(
    "answer",
    [
        SPLIT_BY_THE_CUT,  # repro A: a word's end near the cut
        "x" * 3994 + "-Robinhood",  # no word's end near: a hard cut, then masked again
        "See https://example.com\nRobin%20Example for the notes.",  # the JSON joins two tokens
        "Notes:\tRobin led it.\nRobin reviewed it.",  # escapes in the prompt's JSON
        "Write to robin@example.net or Robin.",
        "A short answer with no contact.",
    ],
)
def test_outbound_text_is_what_the_wrapper_leaves_unchanged(answer):
    question, shown = review.outbound(review.ShownRedactor(IDS), QUESTION, answer)

    assert _stable(IDS, question, shown)
    assert len(shown) <= review.MAX_ANSWER_CHARS and question == QUESTION
    assert "Robin " not in shown and "robin@" not in shown


def test_a_cut_ends_at_a_word_s_end_rather_than_leaving_a_fragment():
    _, shown = review.outbound(review.ShownRedactor(IDS), None, SPLIT_BY_THE_CUT)

    assert shown == ("word " * 799).rstrip()  # "Robin" of "Robinhood" is not sent or masked


def test_a_question_is_cut_and_checked_the_same_way():
    asked = "word " * 119 + "Robinhood question?"
    question, _ = review.outbound(review.ShownRedactor(IDS), asked, "An answer.")

    assert question == ("word " * 119).rstrip() and len(question) <= review.MAX_QUESTION_CHARS


@pytest.mark.parametrize("owner", ["Jordan Link", "Sam Name", "Ada Email", "Lee Phone"])
def test_an_owner_named_like_a_label_still_gets_a_settled_preview(owner):
    ids = privacy.Identifiers(names=(owner,))
    page = f"https://example.com/{owner.replace(' ', '-')}"  # a link with a contact in it
    answer = f"{owner} wrote it: {page}, a@example.org or 2025550147."

    _, shown = review.outbound(review.ShownRedactor(ids), None, answer)

    assert _stable(ids, None, shown)
    assert owner.split()[0] not in shown and "[…]" in shown


def test_a_revision_fingerprints_the_exact_user_prompt():
    prompt = review.user_prompt(QUESTION, "An answer.")
    assert json.loads(prompt) == {"answer": "An answer.", "question": QUESTION}
    assert (
        review.revision_of(QUESTION, "An answer.")
        == review.hashlib.sha256(prompt.encode()).hexdigest()
    )
    alone = '{"answer": "An answer."}'  # a question kept local is not in the prompt at all
    assert review.user_prompt(None, "An answer.") == alone
    assert (
        review.revision_of(None, "An answer.") == review.hashlib.sha256(alone.encode()).hexdigest()
    )


# --------------------------------------------------------------------------
# Repro A over the route: what the preview showed is what is sent
# --------------------------------------------------------------------------


@pytest.mark.parametrize("answer", [SPLIT_BY_THE_CUT, "x" * 3994 + "-Robinhood"])
async def test_the_notebook_receives_the_preview_s_prompt_exactly(
    review_client, monkeypatch, answer
):
    client, db, path = review_client
    answer_id = db.add_answer(answer)
    provider = ScriptedProvider(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    [shown] = (await client.get(f"{path}/preview")).json()["items"]

    response = await approve(client, path, answer_id)

    assert response.status_code == 200 and response.json()["reviewed"] == [answer_id]
    [(_system, user)] = provider.prompts
    assert user == review.user_prompt(shown["question"], shown["answer"])
    assert "JR_PRIVATE" not in user
    assert shown["revision"] == review.revision_of(shown["question"], shown["answer"])


# --------------------------------------------------------------------------
# Repro B: a contact added after the approval check refuses, nothing sent
# --------------------------------------------------------------------------


async def test_a_contact_added_after_the_approval_check_sends_nothing(
    review_client, monkeypatch, contacts
):
    client, db, path = review_client
    answer_id = db.add_answer(f"I paired with {ADDED} on the queue design.")
    provider = ScriptedProvider(model_reply(DEPTH))

    def build_after_the_check() -> ScriptedProvider:
        contacts.names.append(ADDED)  # the approval passed; the wrapper's read sees it
        return provider

    monkeypatch.setattr(engine, "kaggle_provider", build_after_the_check)
    [shown] = (await client.get(f"{path}/preview")).json()["items"]
    assert ADDED in shown["answer"]

    refused = await client.post(path, json=ticked((answer_id, shown["revision"])))

    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "invalid_state"
    assert "Reload the preview" in refused.json()["error"]["message"]
    assert provider.prompts == [] and db.commits == 0

    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    [fresh] = (await client.get(f"{path}/preview")).json()["items"]
    assert ADDED not in fresh["answer"] and "[name]" in fresh["answer"]
    renewed = await client.post(path, json=ticked((answer_id, fresh["revision"])))
    assert renewed.status_code == 200
    assert provider.prompts[0][1] == review.user_prompt(fresh["question"], fresh["answer"])


async def test_every_prompt_is_checked_before_the_first_is_sent(
    review_client, monkeypatch, contacts
):
    client, db, path = review_client
    clean = db.add_answer("I compared two queue designs.")
    risky = db.add_answer(f"{ADDED} reviewed the rollout.")
    provider = ScriptedProvider(model_reply(DEPTH))

    def build_after_the_check() -> ScriptedProvider:
        contacts.names.append(ADDED)
        return provider

    monkeypatch.setattr(engine, "kaggle_provider", build_after_the_check)
    items = (await client.get(f"{path}/preview")).json()["items"]
    revisions = {i["answer_id"]: i["revision"] for i in items}

    refused = await client.post(path, json=ticked(*((i, revisions[i]) for i in (clean, risky))))

    assert refused.status_code == 409 and provider.prompts == []  # not even the clean one


async def test_the_wrapper_reads_the_contacts_once_for_a_review(
    review_client, monkeypatch, contacts
):
    client, db, path = review_client
    answers = [db.add_answer(f"Answer {n} about queues.") for n in range(3)]
    provider = ScriptedProvider(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    before = contacts.reads

    response = await approve(client, path, *answers)

    assert response.status_code == 200 and len(provider.prompts) == 3
    assert contacts.reads - before == 3  # the preview, the POST's check, the wrapper's one read


async def test_postgres_a_contact_saved_after_the_approval_check_sends_nothing(
    client: AsyncClient, committing_sessionmaker: Any, monkeypatch
):
    """codex-2's repro B against the real contact read and the marked test database."""
    real_read = privacy.read_identifiers
    pending: list[str] = []

    async def read_from_the_database() -> privacy.Identifiers:
        async with committing_sessionmaker() as db:
            for name in pending:
                user = User(email=f"{name.split()[0].lower()}@example.com")
                db.add(user)
                await db.flush()
                db.add(Candidate(user_id=user.id, name=name, email=user.email))
            pending.clear()
            await db.commit()
            return await real_read(db)

    monkeypatch.setattr(privacy, "load_identifiers", read_from_the_database)
    provider = ScriptedProvider(model_reply(DEPTH))

    def build_after_the_check() -> ScriptedProvider:
        pending.append(ADDED)
        return provider

    async with open_live(client, committing_sessionmaker) as live:
        monkeypatch.setattr(engine, "kaggle_provider", build_after_the_check)
        session_id, (answer_id,) = await finished(live, f"{ADDED} and I split the queue work.")
        path = f"{BASE}/sessions/{session_id}/review"
        [shown] = (await client.get(f"{path}/preview")).json()["items"]
        assert ADDED in shown["answer"]

        refused = await client.post(path, json=ticked((answer_id, shown["revision"])))

        assert refused.status_code == 409 and provider.prompts == []
        [fresh] = (await client.get(f"{path}/preview")).json()["items"]
        assert ADDED not in fresh["answer"]
        monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
        renewed = await client.post(path, json=ticked((answer_id, fresh["revision"])))
        assert renewed.status_code == 200
        assert provider.prompts[0][1] == review.user_prompt(fresh["question"], fresh["answer"])
