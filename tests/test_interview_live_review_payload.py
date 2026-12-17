"""Reviews 59 and 66 (briefs 63 and 67): the notebook receives exactly the prompt the
owner approved.

codex-2's repros: A, the 4,000-character cut leaving "Robin" of "Robinhood",
which the wrapper then masked; B, a contact added after the approval check,
which the wrapper then masked. Review 66: "Maple Finch", a contact added
between two calls of one review, and contacts named "Jordan Answer" and
"Jordan Question", whose words matched the prompt's keys.

The lead's decision (review 66): the POST reads the contacts once, under the
session lock, and that snapshot masks and checks every answer and is what the
wrapper's check mode compares against. A contact added after it does not
change the strings the owner approved; the next preview masks it. Masking and
checking work on the answer and question values, never the prompt's keys.
Every test uses the real privacy wrapper around a scripted notebook; nothing
reaches a model.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import AsyncClient

from packages.core.models import Candidate, User
from packages.interview.live import engine, review
from packages.llm import privacy
from tests.interview_live_review_support import (
    ANSWER,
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
MID_BATCH = "Maple Finch"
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
    """What the wrapper's check asks: would its masking leave every value unchanged?"""
    redactor = privacy.Redactor(identifiers)
    return all(redactor.mask(value) == value for value in (question, answer) if value is not None)


class HeldFirst(ScriptedProvider):
    """Runs `during_first` while the first call is in flight, as codex-2's probe held it."""

    def __init__(self, reply: str, during_first) -> None:
        super().__init__(reply)
        self.during_first = during_first

    async def complete(self, system, user, **kwargs):
        reply = await super().complete(system, user, **kwargs)
        if len(self.prompts) == 1:
            await self.during_first()
            await asyncio.sleep(0)
        return reply


# --------------------------------------------------------------------------
# The payload builder
# --------------------------------------------------------------------------


IDS = privacy.Identifiers(names=(CONTACT,), emails=("robin@example.net",))


@pytest.mark.parametrize(
    "answer",
    [
        SPLIT_BY_THE_CUT,  # repro A: a word's end near the cut
        "x" * 3994 + "-Robinhood",  # no word's end near: a hard cut, then masked again
        "See https://example.com\nRobin%20Example for the notes.",  # a link, a name below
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


@pytest.mark.parametrize("owner", ["Jordan Answer", "Jordan Question"])
def test_a_contact_named_like_a_key_leaves_a_clean_answer_alone(owner):
    """Review 66, finding 3: the keys are this application's words, never masked."""
    ids = privacy.Identifiers(names=(owner,))

    question, shown = review.outbound(review.ShownRedactor(ids), QUESTION, ANSWER)

    assert (question, shown) == (QUESTION, ANSWER)
    assert json.loads(review.user_prompt(question, shown)) == {
        "answer": ANSWER,
        "question": QUESTION,
    }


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
# Finding 3 over the route: contact words that match the prompt's keys
# --------------------------------------------------------------------------


@pytest.mark.parametrize("owner", ["Jordan Answer", "Jordan Question"])
async def test_a_contact_named_like_a_key_gets_a_clean_preview_and_send(
    review_client, monkeypatch, contacts, owner
):
    client, db, path = review_client
    contacts.names = [owner]
    answer_id = db.add_answer()
    provider = ScriptedProvider(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    preview = await client.get(f"{path}/preview")
    assert preview.status_code == 200, preview.text
    [shown] = preview.json()["items"]
    assert (shown["question"], shown["answer"]) == (QUESTION, ANSWER)

    response = await approve(client, path, answer_id)

    assert response.status_code == 200 and response.json()["reviewed"] == [answer_id]
    assert provider.prompts[0][1] == review.user_prompt(QUESTION, ANSWER)


# --------------------------------------------------------------------------
# Finding 2: one contact snapshot per POST (the lead's decision)
# --------------------------------------------------------------------------


async def test_a_contact_added_after_the_preview_refuses_the_approval(
    review_client, monkeypatch, contacts
):
    """The POST's snapshot masks it, so the text is no longer what was approved."""
    client, db, path = review_client
    answer_id = db.add_answer(f"I paired with {ADDED} on the queue design.")
    provider = ScriptedProvider(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    [shown] = (await client.get(f"{path}/preview")).json()["items"]
    assert ADDED in shown["answer"]
    contacts.names.append(ADDED)

    refused = await client.post(path, json=ticked((answer_id, shown["revision"])))

    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "invalid_state"
    assert "Reload the preview" in refused.json()["error"]["message"]
    assert provider.prompts == [] and db.commits == 0
    [fresh] = (await client.get(f"{path}/preview")).json()["items"]
    assert ADDED not in fresh["answer"] and "[name]" in fresh["answer"]
    renewed = await client.post(path, json=ticked((answer_id, fresh["revision"])))
    assert renewed.status_code == 200
    assert provider.prompts[0][1] == review.user_prompt(fresh["question"], fresh["answer"])


@pytest.mark.parametrize("when", ["before_the_first_call", "between_calls"])
async def test_a_contact_added_after_the_snapshot_does_not_change_the_approved_strings(
    review_client, monkeypatch, contacts, when
):
    """codex-2's "Maple Finch", now the documented guarantee: the owner approved these
    exact strings with the name visible; the next preview masks it."""
    client, db, path = review_client
    first = db.add_answer("I compared two queue designs.")
    second = db.add_answer(f"I compared two queue designs with {MID_BATCH}.")

    async def add_the_contact() -> None:
        if when == "between_calls":
            contacts.names.append(MID_BATCH)

    provider = HeldFirst(model_reply(DEPTH), add_the_contact)

    def build() -> ScriptedProvider:
        if when == "before_the_first_call":
            contacts.names.append(MID_BATCH)  # after the POST's read and its checks
        return provider

    monkeypatch.setattr(engine, "kaggle_provider", build)
    items = {i["answer_id"]: i for i in (await client.get(f"{path}/preview")).json()["items"]}
    approved = [items[first], items[second]]
    reads = contacts.reads

    response = await client.post(
        path, json=ticked(*((i["answer_id"], i["revision"]) for i in approved))
    )

    assert response.status_code == 200, response.text
    assert sorted(response.json()["reviewed"]) == sorted([first, second])
    sent = [user for _system, user in provider.prompts]
    assert sent == [review.user_prompt(i["question"], i["answer"]) for i in approved]
    assert MID_BATCH in sent[1]
    assert contacts.reads - reads == 1  # the POST's one read; the wrapper reads none
    [later] = [
        i for i in (await client.get(f"{path}/preview")).json()["items"] if i["answer_id"] == second
    ]
    assert MID_BATCH not in later["answer"] and later["revision"] != items[second]["revision"]


async def test_one_contact_read_per_request(review_client, monkeypatch, contacts):
    client, db, path = review_client
    answers = [db.add_answer(f"Answer {n} about queues.") for n in range(3)]
    provider = ScriptedProvider(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    before = contacts.reads
    items = (await client.get(f"{path}/preview")).json()["items"]
    assert contacts.reads - before == 1
    revisions = {i["answer_id"]: i["revision"] for i in items}

    response = await client.post(path, json=ticked(*((a, revisions[a]) for a in answers)))

    assert response.status_code == 200 and len(provider.prompts) == 3
    assert contacts.reads - before == 2  # the preview's, the POST's; none per call


def _candidate(question: str | None, answer: str) -> review.Candidate:
    """A candidate built by hand, bypassing `candidates`, to reach the wrapper's check."""
    return review.Candidate(
        answer_id=uuid4(),
        question_seq=0,
        question=question,
        answer=answer,
        prompt=review.user_prompt(question, answer),
        revision=review.revision_of(question, answer),
        transcript=answer,
        flag_reason=None,
        reviewed=False,
    )


async def test_the_wrapper_checks_every_prompt_against_the_snapshot_before_any_call(
    monkeypatch,
):
    provider = ScriptedProvider(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    clean, unmasked = _candidate(None, "A clean answer."), _candidate(None, f"{CONTACT} led it.")

    with pytest.raises(review.PayloadChanged):
        await review.content_review([clean, unmasked], IDS)

    assert provider.prompts == []  # not even the clean one


async def test_a_refusal_after_a_call_is_not_reported_as_nothing_sent(monkeypatch):
    """Cannot happen with one snapshot; if it did, "nothing was sent" would be untrue."""
    provider = ScriptedProvider(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    async def no_preflight(self, *users: str) -> None:
        return None

    monkeypatch.setattr(privacy.PrivacyProvider, "verify", no_preflight)
    clean, unmasked = _candidate(None, "A clean answer."), _candidate(None, f"{CONTACT} led it.")

    with pytest.raises(review.ReviewUnavailable):
        await review.content_review([clean, unmasked], IDS)

    assert len(provider.prompts) == 1 and CONTACT not in repr(provider.prompts)


async def test_postgres_the_snapshot_holds_for_contacts_saved_in_the_database(
    client: AsyncClient, committing_sessionmaker: Any, monkeypatch
):
    """codex-2's probes against the real contact read and the marked test database."""

    async def read_from_the_database() -> privacy.Identifiers:
        async with committing_sessionmaker() as db:
            return await privacy.read_identifiers(db)

    async def save(name: str) -> None:
        async with committing_sessionmaker() as db:
            user = User(email=f"{name.split()[0].lower()}@example.com")
            db.add(user)
            await db.flush()
            db.add(Candidate(user_id=user.id, name=name, email=user.email))
            await db.commit()

    monkeypatch.setattr(privacy, "load_identifiers", read_from_the_database)
    provider = HeldFirst(model_reply(DEPTH), lambda: save(MID_BATCH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    async with open_live(client, committing_sessionmaker) as live:
        session_id, (stale, first, second) = await finished(
            live,
            f"{ADDED} and I split the queue work.",
            "I compared two queue designs.",
            f"I compared two queue designs with {MID_BATCH}.",
        )
        path = f"{BASE}/sessions/{session_id}/review"
        items = {i["answer_id"]: i for i in (await client.get(f"{path}/preview")).json()["items"]}
        await save(ADDED)  # after the preview, before the POST

        refused = await client.post(path, json=ticked((stale, items[stale]["revision"])))

        assert refused.status_code == 409 and provider.prompts == []
        approved = [items[first], items[second]]
        response = await client.post(
            path, json=ticked(*((i["answer_id"], i["revision"]) for i in approved))
        )
        assert response.status_code == 200, response.text
        sent = [user for _system, user in provider.prompts]
        assert sent == [review.user_prompt(i["question"], i["answer"]) for i in approved]
        later = {i["answer_id"]: i for i in (await client.get(f"{path}/preview")).json()["items"]}
        assert ADDED not in later[stale]["answer"] and MID_BATCH not in later[second]["answer"]
