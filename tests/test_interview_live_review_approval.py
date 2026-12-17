"""Approval is bound to the text the owner saw (review 53, brief 54).

The preview masks contacts as the privacy wrapper would and fingerprints the
outbound text; the POST refuses an approval whose revision is no longer what
it would send, a repeated id, and says per answer what happened. Recorded
replies only: an autouse fixture fails any test that builds a provider it did
not script.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient

from packages.interview.live import engine, review, vetted
from packages.interview.live.contracts import ReviewResult
from packages.llm import privacy
from tests.interview_live_review_support import (
    ANSWER,
    DEPTH,
    OUTLINE,
    PRIVATE_MARKER,
    QUESTION,
    STALE,
    Builds,
    ReviewDb,
    approve,
    finished,
    forbid_providers,
    model_reply,
    review_app,
    ticked,
    use_contacts,
)
from tests.interview_live_support import BASE, ScriptedProvider, open_live


@pytest.fixture(autouse=True)
def forbid_real_notebook(monkeypatch: pytest.MonkeyPatch) -> None:
    forbid_providers(monkeypatch)


@pytest.fixture
def local_contacts(monkeypatch: pytest.MonkeyPatch) -> None:
    use_contacts(monkeypatch)


@pytest_asyncio.fixture
async def review_client(
    monkeypatch: pytest.MonkeyPatch, local_contacts: None
) -> AsyncIterator[tuple[AsyncClient, ReviewDb, str]]:
    async with review_app(monkeypatch) as opened:
        yield opened


# --------------------------------------------------------------------------
# Review 53 (brief 54): approval is bound to the text the owner saw
# --------------------------------------------------------------------------


async def test_a_revision_fingerprints_the_exact_outbound_text(review_client):
    client, db, path = review_client
    bank = db.add_answer()
    local = db.add_answer(source="plan", question=f"Explain {PRIVATE_MARKER}.", key="plan:x")

    items = {i["answer_id"]: i for i in (await client.get(f"{path}/preview")).json()["items"]}

    assert items[bank]["revision"] == review.revision_of(QUESTION, ANSWER)
    assert items[local]["revision"] == review.revision_of(None, ANSWER)
    assert items[bank]["revision"] != items[local]["revision"]
    db.turns[1].text = f"{ANSWER} One more sentence."
    again = {i["answer_id"]: i for i in (await client.get(f"{path}/preview")).json()["items"]}
    assert again[bank]["revision"] != items[bank]["revision"]


async def test_an_answer_edited_after_the_preview_is_refused_and_nothing_is_sent(
    review_client, monkeypatch
):
    client, db, path = review_client
    answer_id = db.add_answer("I compared two queue designs. SafePreviewCanary.")
    builds = Builds(ScriptedProvider(model_reply(DEPTH)))
    monkeypatch.setattr(engine, "kaggle_provider", builds)
    [shown] = (await client.get(f"{path}/preview")).json()["items"]

    db.turns[1].text = "I need visa sponsorship. UnseenStaleApprovalCanary."
    response = await client.post(path, json=ticked((answer_id, shown["revision"])))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_state"
    assert "nothing was sent" in response.json()["error"]["message"]
    assert builds.count == 0 and builds.provider.prompts == [] and db.commits == 0


async def test_the_preview_masks_contacts_and_the_notebook_receives_exactly_that(
    review_client, monkeypatch
):
    """The wrapper still runs; it finds nothing left to mask."""
    client, db, path = review_client
    answer = (
        "Robin Example compared two queue designs. "
        "Write to review53canary@example.org or call +1 415 555 0100."
    )
    answer_id = db.add_answer(answer)
    provider = ScriptedProvider(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    [shown] = (await client.get(f"{path}/preview")).json()["items"]
    response = await client.post(path, json=ticked((answer_id, shown["revision"])))

    assert shown["answer"] == (
        "[name] compared two queue designs. Write to [email] or call [phone]."
    )
    assert shown["revision"] == review.revision_of(shown["question"], shown["answer"])
    assert response.status_code == 200
    sent = json.loads(provider.prompts[0][1])
    assert sent == {"question": shown["question"], "answer": shown["answer"]}
    for raw in ("Robin", "review53canary", "415 555"):
        assert raw not in repr(provider.prompts)


async def test_a_contact_added_after_the_preview_refuses_the_old_approval(
    review_client, monkeypatch
):
    """The transcript did not change, but what would be sent did."""
    client, db, path = review_client
    answer_id = db.add_answer("Sam Lee and I compared two queue designs.")
    builds = Builds(ScriptedProvider(model_reply(DEPTH)))
    monkeypatch.setattr(engine, "kaggle_provider", builds)
    [shown] = (await client.get(f"{path}/preview")).json()["items"]

    async def more_contacts() -> privacy.Identifiers:
        return privacy.Identifiers(names=("Robin Example", "Sam Lee"))

    monkeypatch.setattr(privacy, "load_identifiers", more_contacts)
    response = await client.post(path, json=ticked((answer_id, shown["revision"])))

    assert "Sam Lee" in shown["answer"]
    assert response.status_code == 409 and builds.count == 0


async def test_unreadable_contacts_show_and_send_nothing(review_client, monkeypatch):
    client, db, path = review_client
    answer_id = db.add_answer("Robin Example compared two queue designs.")

    async def unreadable() -> privacy.Identifiers:
        raise RuntimeError(PRIVATE_MARKER)

    monkeypatch.setattr(privacy, "load_identifiers", unreadable)
    shown = await client.get(f"{path}/preview")
    sent = await client.post(path, json=ticked((answer_id, STALE)))

    for response in (shown, sent):
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "internal_error"
        assert "Robin" not in response.text and PRIVATE_MARKER not in response.text
    assert db.commits == 0


async def test_repeated_ids_are_refused_before_any_provider(review_client, monkeypatch):
    client, db, path = review_client
    answer_id = db.add_answer()
    builds = Builds(ScriptedProvider(model_reply(DEPTH)))
    monkeypatch.setattr(engine, "kaggle_provider", builds)
    [shown] = (await client.get(f"{path}/preview")).json()["items"]

    twice = ticked((answer_id, shown["revision"]), (answer_id, shown["revision"]))
    response = await client.post(path, json=twice)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
    assert builds.count == 0 and db.commits == 0


@pytest.mark.parametrize(
    "text, word",
    [
        ("My target total annual package is negotiable.", "package"),  # codex-2's review 59
        ("My permission to take employment here expires next month.", "permission"),  # review 53
    ],
)
async def test_no_note_can_carry_the_answer_s_words(review_client, monkeypatch, text, word):
    """A note is a category, a status and a vetted phrase: nothing the model wrote."""
    client, db, path = review_client
    answer_id = db.add_answer(text)
    provider = ScriptedProvider(
        model_reply(
            {**DEPTH, "evidence": text},  # an exact sentence of the answer
            {**DEPTH, "evidence": None},  # the old field, even empty
            {**DEPTH, "detail": f"{DEPTH['detail']} {text}"},
            {**OUTLINE, "detail": text},
            DEPTH,
        )
    )
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    response = await approve(client, path, answer_id)

    assert response.status_code == 200
    assert response.json()["reviewed"] == [answer_id]
    notes = response.json()["report"]["questions"][0]["notes"]
    assert [n["detail"] for n in notes if n["source"] == "model"] == [DEPTH["detail"]]
    stored = json.dumps(db.turns[1].notes) + json.dumps(db.row.report["questions"][0]["notes"])
    assert text not in stored and word not in stored
    assert "evidence" not in review._SYSTEM


def test_every_phrase_a_note_can_hold_is_fixed_and_clear_of_protected_topics():
    phrases = [p for by_status in vetted.DETAILS.values() for ps in by_status.values() for p in ps]
    for phrase in (*phrases, *vetted.OUTLINES):
        assert engine.doubtful_reason(phrase) is None, phrase


async def test_an_unusable_reply_is_listed_as_skipped_and_can_be_retried(
    review_client, monkeypatch
):
    client, db, path = review_client
    answer_id = db.add_answer()
    provider = ScriptedProvider("this is not a review reply")
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    first = await approve(client, path, answer_id)
    provider.reply = model_reply(DEPTH)
    second = await approve(client, path, answer_id)

    assert first.status_code == 200
    assert first.json()["reviewed"] == []
    assert first.json()["skipped"] == [{"answer_id": answer_id, "reason": "no_admissible_notes"}]
    assert second.json()["reviewed"] == [answer_id] and second.json()["skipped"] == []
    # The first stores only the missing report (review 72, brief 75); the second, the notes.
    assert len(provider.prompts) == 2 and db.commits == 2
    assert all(n["source"] != "model" for n in first.json()["report"]["questions"][0]["notes"])


async def test_each_ticked_answer_says_what_happened_to_it(review_client, monkeypatch):
    client, db, path = review_client
    noted = db.add_answer()
    empty = db.add_answer("I measured both designs under load.")
    done = db.add_answer("I wrote the runbook.")
    db.turns[5].notes = [*db.turns[5].notes, {**DEPTH, "source": "model"}]

    class OneUsableReply(ScriptedProvider):
        async def complete(self, system, user, **kwargs):
            usable = json.loads(user)["answer"] == ANSWER
            self.reply = model_reply(DEPTH) if usable else model_reply({"category": "made_up"})
            return await super().complete(system, user, **kwargs)

    provider = OneUsableReply("")
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    response = await approve(client, path, done, empty, noted)

    assert response.status_code == 200
    result = ReviewResult.model_validate(response.json())
    assert [str(i) for i in result.reviewed] == [noted]
    assert [(str(s.answer_id), s.reason) for s in result.skipped] == [
        (done, "already_reviewed"),
        (empty, "no_admissible_notes"),
    ]
    assert len(provider.prompts) == 2


async def test_postgres_an_approval_from_before_a_correction_sends_nothing(
    client: AsyncClient, committing_sessionmaker: Any, local_contacts: None, monkeypatch
):
    """codex-2's probe: preview, correct the answer, then approve what was previewed."""
    async with open_live(client, committing_sessionmaker) as live:
        original = "I compared two queue designs. SafePreviewCanary."
        replacement = "I need visa sponsorship. UnseenStaleApprovalCanary."
        builds = Builds(ScriptedProvider(model_reply(DEPTH)))
        monkeypatch.setattr(engine, "kaggle_provider", builds)
        session_id, (answer_id,) = await finished(live, original)
        path = f"{BASE}/sessions/{session_id}/review"
        [shown] = (await client.get(f"{path}/preview")).json()["items"]
        report = (await client.get(f"{BASE}/sessions/{session_id}/report")).json()
        seq = next(q["question_seq"] for q in report["questions"] if q["answer"]) + 1
        corrected = await client.patch(
            f"{BASE}/sessions/{session_id}/turns/{seq}", json={"text": replacement}
        )
        assert corrected.status_code == 200

        stale = await client.post(path, json=ticked((answer_id, shown["revision"])))
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "invalid_state"
        assert builds.count == 0 and builds.provider.prompts == []

        [fresh] = (await client.get(f"{path}/preview")).json()["items"]
        assert fresh["flag_reason"] == "work_authorization"
        assert fresh["revision"] != shown["revision"]
        renewed = await client.post(path, json=ticked((answer_id, fresh["revision"])))
        assert renewed.status_code == 200
        assert json.loads(builds.provider.prompts[0][1])["answer"] == replacement
        assert "SafePreviewCanary" not in repr(builds.provider.prompts)
