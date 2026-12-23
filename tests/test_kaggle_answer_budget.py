"""Coach and the reviews fit the answer the Kaggle client and its helper allow.

Both asked for more than the 1,024 tokens allowed until 2026-12-22, so every
request was refused before it was sent. Each was tested only with a fake
provider, which has no limit.
"""

import json
from typing import Any
from uuid import UUID

import pytest
from pydantic import SecretStr

from apps.api.provider_errors import provider_error
from packages.interview import coach
from packages.interview.coding import review
from packages.llm import kaggle
from packages.llm.provider import AnswerCutOff
from scripts import kaggle_qwen4_helper as helper

SERVER = "https://kkb-production.jupyter-proxy.kaggle.net/k/123/synthetic-credential/proxy"
QWEN4 = kaggle.QWEN4_MODEL
QWEN27 = kaggle.QWEN38_MODEL
FEEDBACK = json.dumps({"correctness": ["Handles the empty list."]})


class Notebook:
    """The notebook end of the connection: reports health, records requests."""

    def __init__(self, model: str = QWEN4, revision: int | None = None, **answer: Any) -> None:
        self.model = model
        self.revision = helper.HELPER_REVISION if revision is None else revision
        self.answer = {"status": "ok", "text": FEEDBACK, **answer}
        self.sent: list[dict[str, Any]] = []

    async def health(self, provider: kaggle.KaggleProvider) -> kaggle.KaggleStatus:
        provider.model, provider._helper = self.model, kaggle.HELPERS[self.model]
        return kaggle.KaggleStatus(
            state="ready",
            detail="ready",
            model=self.model,
            context_tokens=kaggle.CONTEXT_TOKENS[self.model],
            agent_slots=4,
            helper_revision=self.revision if self.model == QWEN4 else None,
        )

    async def run(self, payload: str) -> dict[str, Any]:
        self.sent.append(json.loads(payload))
        return {"model": self.model, **self.answer}


@pytest.fixture
def connect(monkeypatch: pytest.MonkeyPatch):
    def install(notebook: Notebook) -> kaggle.KaggleProvider:
        monkeypatch.setattr(kaggle.KaggleProvider, "health", lambda self: notebook.health(self))
        monkeypatch.setattr(
            kaggle.KaggleProvider, "_complete_with_agents", lambda self, body: notebook.run(body)
        )
        monkeypatch.setattr(kaggle, "record", lambda *args, **kwargs: None)
        monkeypatch.setattr(kaggle.timing, "note_kaggle", lambda *args, **kwargs: None)
        return kaggle.KaggleProvider(
            connection=kaggle.Connection(server_url=SecretStr(SERVER), kernel_id=UUID(int=1)),
            model=notebook.model,
        )

    return install


async def _coach(monkeypatch: pytest.MonkeyPatch, provider: kaggle.KaggleProvider):
    monkeypatch.setattr(coach, "coach_provider", lambda: provider)
    answer = "I built a data pipeline in Python that cut the nightly load to ten minutes."
    return await coach.evaluate_answer(
        coach.CoachInput(question="Tell me about a project.", transcript=answer), use_kaggle=True
    )


@pytest.mark.parametrize(("model", "revision"), [(QWEN4, None), (QWEN4, 1), (QWEN27, None)])
async def test_a_review_reaches_every_loadable_model_and_helper(connect, model, revision):
    notebook = Notebook(model, revision)

    feedback = await review.run_review(connect(notebook), "system", "user", review.CodingFeedback)

    assert feedback.correctness == ["Handles the empty list."]
    assert len(notebook.sent) == 1


async def test_coach_reaches_qwen4(monkeypatch, connect):
    notebook = Notebook(text="not a report")

    await _coach(monkeypatch, connect(notebook))

    assert notebook.sent, "the request was refused before it was sent"
    assert notebook.sent[0]["max_tokens"] == coach.COACH_MAX_TOKENS


def test_the_helper_takes_what_the_client_may_ask_for():
    assert kaggle.MAX_ANSWER_TOKENS[QWEN4] == helper.MAX_ANSWER_TOKENS
    assert kaggle.LONG_ANSWER_REVISION <= helper.HELPER_REVISION


async def test_an_older_helper_is_named_before_anything_is_sent(monkeypatch, connect):
    notebook = Notebook(revision=1)

    outcome = await _coach(monkeypatch, connect(notebook))

    assert notebook.sent == []
    assert outcome.mode == "offline_metrics"
    assert "helper in your Kaggle notebook is out of date" in (outcome.kaggle_notice or "")


async def test_a_long_answer_is_refused_for_a_model_that_cannot_write_it(connect):
    notebook = Notebook(QWEN27)

    with pytest.raises(kaggle.LLMError, match="answer budget"):
        await connect(notebook).complete("system", "user", max_tokens=1025)

    assert notebook.sent == []


async def test_a_cut_off_answer_says_so(monkeypatch, connect):
    provider = connect(Notebook(status="truncated", text=None))

    with pytest.raises(AnswerCutOff) as failed:
        await provider.complete("system", "user")
    outcome = await _coach(monkeypatch, provider)

    assert "cut off" in provider_error(failed.value).message
    assert "cut off" in (outcome.kaggle_notice or "")


def test_coach_does_not_ask_for_the_transcript_back():
    assert "original_answer" not in coach.SYSTEM_PROMPT


async def test_the_report_still_carries_the_transcript(monkeypatch, connect):
    outcome = await _coach(monkeypatch, connect(Notebook(text="not a report")))

    assert outcome.report.original_answer.startswith("I built a data pipeline")
