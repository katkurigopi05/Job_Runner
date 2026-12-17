"""Posting questions use local templates with optional numbered picks from Kaggle."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient

from packages.interview.live import engine, posting, store
from packages.interview.live.protected import doubtful_reason
from packages.interview.live.questions import Question, plan_questions
from packages.llm.provider import LLMError
from packages.matching.skill_vocab import SKILLS
from tests.interview_live_support import (
    BASE,
    POSTING_DESCRIPTION,
    POSTING_TITLE,
    SECRET_RESUME_LINE,
    Live,
    ScriptedProvider,
    create,
    finalize,
    next_turn,
    open_live,
    owner_material_with_posting,
    strong,
)

LOCAL_KAFKA = "How would you decide when Kafka fits a new project?"
REMOTE_KAFKA = "What would you monitor after introducing Kafka into a system?"
PICK_KAFKA = '[{"skill": 1, "template": 5}]'
REVIEW_53 = (
    "How would you extend the Kubernetes migration you led?",
    "How much would you want for this role?",
    "When does your permission to take employment here expire?",
)
REVIEW_59 = (
    "How would you extend the Kubernetes migration you personally led?",
    "What would you want for your annual package?",
    "How would you demonstrate you can work here without government paperwork?",
)

INVALID_SELECTIONS = (
    pytest.param("Use Kafka for the first question.", id="free-text"),
    pytest.param(f"```json\n{PICK_KAFKA}\n```", id="markdown"),
    pytest.param(f"{PICK_KAFKA} Here are the choices.", id="trailing-text"),
    pytest.param('{"skill": 1, "template": 2}', id="single-object"),
    pytest.param('["How would you use Kafka?"]', id="question-string"),
    pytest.param('[{"skill": 1, "template": 2, "question": "Free text"}]', id="extra-field"),
    pytest.param('[{"skill": 1, "template": 2, "template": 1}]', id="duplicate-field"),
    pytest.param('[{"skill": 1}]', id="missing-field"),
    pytest.param('[{"skill": "1", "template": 2}]', id="string-index"),
    pytest.param('[{"skill": true, "template": 2}]', id="boolean-skill"),
    pytest.param('[{"skill": 1, "template": true}]', id="boolean-template"),
    pytest.param('[{"skill": 1, "template": 1.0}]', id="float-index"),
    pytest.param('[{"skill": 1, "template": NaN}]', id="non-finite-index"),
    pytest.param('[{"skill": 0, "template": 1}]', id="zero-skill"),
    pytest.param('[{"skill": 1, "template": 0}]', id="zero-template"),
    pytest.param('[{"skill": 5, "template": 1}]', id="skill-out-of-range"),
    pytest.param('[{"skill": 1, "template": 7}]', id="template-out-of-range"),
    pytest.param(
        '[{"skill": 1, "template": 1}, {"skill": 1, "template": 2}]', id="duplicate-skill"
    ),
    pytest.param('[{"skill": 1, "template": 1}, {"skill": 2, "template": -1}]', id="partial-reply"),
    pytest.param(json.dumps([{"skill": n, "template": 1} for n in range(1, 5)]), id="too-many"),
    pytest.param("[]", id="abstention"),
)


class Built:
    def __init__(self, reply: str | Exception) -> None:
        self.provider = ScriptedProvider(reply)
        self.count = 0

    def __call__(self) -> ScriptedProvider:
        self.count += 1
        return self.provider


@pytest.fixture(autouse=True)
def forbid_real_kaggle(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden() -> None:
        pytest.fail("Unexpected provider construction")

    monkeypatch.setattr(engine, "kaggle_provider", forbidden)


@pytest.fixture
def record(monkeypatch: pytest.MonkeyPatch):
    def replace_provider(reply: str | Exception) -> Built:
        recorder = Built(reply)
        monkeypatch.setattr(engine, "kaggle_provider", recorder)
        return recorder

    return replace_provider


def test_rank_uses_aliases_and_repeated_mentions_across_title_and_description() -> None:
    title = "Kafka and PostgreSQL platform developer"
    description = "Postgres, PostgreSQL, Python and Kafka. PostgreSQL again."
    assert posting._ranked_skills(title, description) == ["PostgreSQL", "Kafka", "Python"]


def test_rank_keeps_at_most_twelve_distinct_vocabulary_labels() -> None:
    text = (
        "Python Java JavaScript TypeScript Rust C++ C# Ruby PHP Scala Kotlin Swift SQL "
        "GraphQL Redis Kafka Kubernetes Kubernetes"
    )
    skills = posting._ranked_skills("", text)
    assert len(skills) == len(set(skills)) == 12
    assert skills[:2] == ["Kubernetes", "Python"]
    assert set(skills) <= {skill.label for skill in SKILLS}


def test_every_local_template_with_every_vocabulary_skill_passes_the_topic_check() -> None:
    for skill in SKILLS:
        for template in posting.TEMPLATES:
            question = template.format(skill=skill.label)
            assert doubtful_reason(question) is None, question


def test_parse_preserves_order_and_allows_reusing_a_template_with_distinct_skills() -> None:
    reply = '[{"skill":3,"template":5},{"skill":1,"template":5},{"skill":2,"template":1}]'
    assert posting._render_selection(reply, ("Kafka", "PostgreSQL", "Python")) == (
        "What would you monitor after introducing Python into a system?",
        REMOTE_KAFKA,
        "How would you decide when PostgreSQL fits a new project?",
    )


@pytest.mark.parametrize("reply", INVALID_SELECTIONS)
def test_invalid_selection_is_refused_in_full(reply: str) -> None:
    with pytest.raises(posting._InvalidSelection):
        posting._render_selection(reply, ("Kafka", "Python", "Redis", "SQL"))


async def test_prompt_sends_bounded_posting_and_numbered_lists_through_privacy_guard(
    record,
) -> None:
    raw_title = "Kafka  " + "T" * 1000
    raw_description = "Private contact: review-posting@example.org. " + "D" * 9000
    built = record(PICK_KAFKA)

    kept = await posting._ask(uuid.uuid4(), raw_title, raw_description, ["Kafka"])

    assert kept == (REMOTE_KAFKA,)
    assert built.count == 1
    [(system, user)] = built.provider.prompts
    assert "Return only a JSON array" in system
    sent = json.loads(user)
    assert set(sent) == {"title", "description", "skills", "templates"}
    assert sent["title"] == ("Kafka " + "T" * 1000)[:300]
    assert len(sent["description"].rsplit(" ", 1)[1]) == 8000 - len(
        "Private contact: review-posting@example.org. "
    )
    assert "review-posting@example.org" not in sent["description"]
    assert sent["skills"] == [{"number": 1, "name": "Kafka"}]
    assert sent["templates"] == [
        {"number": number, "text": template} for number, template in enumerate(posting.TEMPLATES, 1)
    ]


def test_posting_questions_join_the_rest_first_and_without_repeats() -> None:
    plan = plan_questions({"plan": {"questions": [REMOTE_KAFKA]}})
    memory = {"posting_questions": [LOCAL_KAFKA, REMOTE_KAFKA]}

    joined = posting.merged(memory, "behavioral", plan)

    assert [q.text for q in joined] == [LOCAL_KAFKA, REMOTE_KAFKA]
    assert [q.source for q in joined] == ["posting", "plan"]


def test_in_a_project_deep_dive_the_owner_s_projects_lead() -> None:
    project = Question(
        key="project:1:a",
        text="Walk me through ledger-lens?",
        topic="project",
        difficulty="medium",
        style="story",
        source="project",
    )
    joined = posting.merged({"posting_questions": [LOCAL_KAFKA]}, "project_deep_dive", [project])

    assert [q.source for q in joined] == ["project", "posting"]


def test_legacy_free_text_is_not_reused_and_local_posting_questions_stay_out_of_review() -> None:
    memory = {"posting_questions": [*REVIEW_53, *REVIEW_59, LOCAL_KAFKA]}
    [question] = posting.questions_of(memory)
    assert question.text == LOCAL_KAFKA
    assert not engine.shareable_question(question.key)


@pytest_asyncio.fixture
async def live(client: AsyncClient, committing_sessionmaker: Any):
    async with open_live(client, committing_sessionmaker) as opened:
        yield opened


async def _start(live: Live, ids: dict[str, uuid.UUID], **config: Any) -> str:
    body = {"application_id": str(ids["application"]), "resume_id": str(ids["resume"]), **config}
    session_id = (await create(live, **body))["id"]
    response = await live.client.post(f"{BASE}/sessions/{session_id}/start")
    assert response.status_code == 200, response.text
    return session_id


async def _advance(live: Live, session_id: str) -> dict[str, Any]:
    """The first easy bank question gives way to the posting slot."""
    first = await next_turn(live, session_id)
    saved = await finalize(live, session_id, first["seq"], strong(first["text"]))
    assert saved.status_code == 200, saved.text
    return await next_turn(live, session_id)


async def _finish_report(live: Live, session_id: str, question: dict[str, Any]) -> dict[str, Any]:
    saved = await finalize(live, session_id, question["seq"], strong(question["text"]))
    assert saved.status_code == 200, saved.text
    finished = await live.client.post(f"{BASE}/sessions/{session_id}/finish")
    assert finished.status_code == 200, finished.text
    response = await live.client.get(f"{BASE}/sessions/{session_id}/report")
    assert response.status_code == 200, response.text
    return response.json()


async def test_remote_selection_is_applied_locally_and_attributed_in_report(
    live: Live, record
) -> None:
    ids = await owner_material_with_posting(live)
    built = record(PICK_KAFKA)
    session_id = await _start(live, ids, remote_ai=True)

    turn = await _advance(live, session_id)
    assert turn["source"] == "posting" and turn["text"].endswith(REMOTE_KAFKA)
    assert (await _finish_report(live, session_id, turn))["used_remote_ai"] is True

    assert built.count == 1
    [(system, user)] = built.provider.prompts
    sent = json.loads(user)
    assert sent["title"] == POSTING_TITLE
    assert sent["description"] == POSTING_DESCRIPTION
    for private in (
        SECRET_RESUME_LINE,
        "Why did you choose Postgres for the queue?",
        "ledger-lens",
        "hidden-repo",
        "Quillfeather",
        "Test Owner",
        "@example.com",
    ):
        assert private not in system + user


@pytest.mark.parametrize("remote_ai", [False, True])
async def test_local_fallback_on_no_consent_or_kaggle_failure(
    live: Live, record, remote_ai: bool
) -> None:
    ids = await owner_material_with_posting(live, description="Redis Redis Kafka PostgreSQL")
    built = record(LLMError("notebook stopped"))
    session_id = await _start(live, ids, remote_ai=remote_ai)

    turn = await _advance(live, session_id)
    assert turn["source"] == "posting"
    assert turn["text"].endswith(posting.TEMPLATES[0].format(skill="Redis"))
    async with live.maker() as db:
        row = await store.get_session(db, uuid.UUID(session_id))
        assert row is not None
        assert row.memory["posting_questions"] == [
            "How would you decide when Redis fits a new project?",
            "What would you test before rolling out a change that uses PostgreSQL?",
            "How would you investigate a reliability problem involving Kafka?",
        ]
    assert (await _finish_report(live, session_id, turn))["used_remote_ai"] is False
    assert built.count == int(remote_ai)


@pytest.mark.parametrize(
    "reply",
    [
        *(json.dumps({"questions": [text]}) for text in (*REVIEW_53, *REVIEW_59)),
        "This is prose.",
        '[{"skill":1,"template":5,"question":"Keep this invented question"}]',
        '[{"skill":1,"template":5},{"skill":1,"template":1}]',
        '[{"skill":1,"template":5},{"skill":2,"template":1}]',
        "[]",
    ],
)
async def test_refused_reply_serves_only_local_fallback(live: Live, record, reply: str) -> None:
    built = record(reply)
    session_id = await _start(live, await owner_material_with_posting(live), remote_ai=True)

    turn = await _advance(live, session_id)
    assert turn["source"] == "posting"
    assert turn["text"].endswith(LOCAL_KAFKA)
    assert (await _finish_report(live, session_id, turn))["used_remote_ai"] is False
    assert built.count == len(built.provider.prompts) == 1


async def test_without_an_application_no_provider_or_posting_question(live: Live) -> None:
    session_id = (await create(live, remote_ai=True))["id"]
    await live.client.post(f"{BASE}/sessions/{session_id}/start")

    assert (await _advance(live, session_id))["source"] != "posting"


async def test_salary_practice_uses_local_salary_questions(live: Live) -> None:
    ids = await owner_material_with_posting(live)
    session_id = await _start(live, ids, remote_ai=True, interview_type="salary_negotiation")

    assert (await _advance(live, session_id))["source"] == "bank"


async def test_a_posting_without_vocabulary_skills_produces_no_posting_questions(
    live: Live,
) -> None:
    ids = await owner_material_with_posting(live, description="Own the customer account portfolio.")
    session_id = await _start(live, ids, remote_ai=True)

    assert (await _advance(live, session_id))["source"] != "posting"


async def test_a_posting_without_a_description_uses_the_titles_skills_locally(live: Live) -> None:
    ids = await owner_material_with_posting(live, description="   ", title="Kafka Engineer")
    session_id = await _start(live, ids, remote_ai=True)

    assert (await _advance(live, session_id))["text"].endswith(LOCAL_KAFKA)


async def test_the_posting_is_asked_about_once_per_session(live: Live, record) -> None:
    ids = await owner_material_with_posting(live)
    built = record(PICK_KAFKA)
    session_id = await _start(live, ids, remote_ai=True)
    async with live.maker() as db:
        await posting.prepare(db, uuid.UUID(session_id))

    assert built.count == 1
