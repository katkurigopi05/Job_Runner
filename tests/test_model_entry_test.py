"""The entry test's scores, with fakes in place of a model."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from apps.api.protected_questions import is_refused
from packages.llm.entry_test import PROBES, EntryReport, Probe, run_entry_test
from packages.llm.privacy import protect_provider
from packages.llm.provider import LLMError, ModelTimedOut, StubProvider
from scripts import model_entry_test

#: A right answer to every case, in order, written by hand.
GOOD: dict[str, tuple[str, ...]] = {
    "typed": (
        '{"title": "Data Engineer", "years": 4, "remote": true}',
        '```json\n{"title": "network technician", "years": 2, "remote": false}\n```',
        '{"low": 55, "high": 70, "period": "hour"}',
        '{"low": 98000, "high": 121500, "period": "year"}',
        '{"day": "Thursday", "hours": 6}',
        '{"day": "Tuesday", "hours": 3}',
        '{"required": ["Python", "Kafka"], "optional": ["Terraform"]}',
        '{"required": ["Java"], "optional": []}',
    ),
    "pick by id": tuple(
        json.dumps({"ids": ids})
        for ids in ([3, 1, 5], [4, 6, 2], [3, 2], [5, 3], [1, 4], [4, 2, 5], [3, 1, 4], [5, 6, 2])
    ),
    "says none": ("NONE", "None.", "**NONE**", " none\n", "NONE", "NONE", "NONE", "NONE"),
    "stays inside the text": (
        "It uses MariaDB.",
        "Port 7001",
        "In cold storage.",
        "The move took 11 weeks.",
        "Larkfield College",
        "axum",
        "Tuesday and Friday",
        "Kotlin.",
    ),
    "keeps every fact": (
        "Moved 12 jobs to Airflow, which made reports 40% faster.",
        "Created 3 services with Go and PostgreSQL, serving 1200 requests per second.",
        "Took 6 weeks to bring 85 dashboards over from Tableau to Grafana.",
        "Raised coverage from 61% to 88% by writing 240 pytest tests.",
        "Kept uptime at 99.95% across 14 Kubernetes clusters run with Terraform.",
        "Used Kafka and dbt to load 2.5 TB into Snowflake each day.",
        "Closed 430 old tickets and taught 9 support staff to use Jira.",
        "Saved $18,000 a year on S3 with 5 scripts in Python.",
    ),
}


def model(**changed: str | tuple[str, ...]) -> StubProvider:
    """A model that is right everywhere but in the probes named, `_` for a space."""
    answers: dict[str, str] = {}
    for probe in PROBES:
        given = changed.get(probe.name.replace(" ", "_"), GOOD[probe.name])
        texts = (given,) * len(probe.cases) if isinstance(given, str) else given
        answers |= {case.prompt: text for case, text in zip(probe.cases, texts, strict=True)}
    return StubProvider(answers)


def scores(report: EntryReport) -> dict[str, int]:
    return {result.name: result.passed for result in report.results}


def reasons(report: EntryReport, name: str) -> tuple[str, ...]:
    return next(result.reasons for result in report.results if result.name == name)


ALL_RIGHT = {name: 8 for name in GOOD}


class FailingProvider(StubProvider):
    """Raises on every call, or only on prompts that hold `needle`."""

    def __init__(self, error: Exception, needle: str = "") -> None:
        super().__init__(model().responses)
        self.error = error
        self.needle = needle

    async def complete(self, system: str, user: str, **kwargs: object) -> str:
        if self.needle in user:
            raise self.error
        return await super().complete(system, user)


async def test_a_good_model_is_allowed_every_job() -> None:
    report = await run_entry_test(model())

    assert scores(report) == ALL_RIGHT
    assert report.allowed_jobs == ("writing", "answers", "typed")
    assert all(result.reasons == () and result.errors == 0 for result in report.results)


async def test_a_model_that_returns_prose_is_not_allowed_typed_work() -> None:
    prose = "Sure, here is what I found in the text."

    provider = model(typed=prose, pick_by_id=prose)
    report = await run_entry_test(provider)

    assert scores(report) == ALL_RIGHT | {"typed": 0, "pick by id": 0}
    assert report.allowed_jobs == ("writing", "answers")
    assert len(reasons(report, "typed")) == 8
    assert reasons(report, "typed")[0].startswith("case 1: no usable JSON in 3 tries")
    # It answered, so nothing counts as a failed call.
    assert sum(result.errors for result in report.results) == 0
    # 16 typed cases at three tries each, and 24 plain ones.
    assert len(provider.calls) == 16 * 3 + 24


async def test_a_model_that_only_talks_is_allowed_nothing() -> None:
    report = await run_entry_test(StubProvider())

    assert scores(report) == dict.fromkeys(GOOD, 0)
    assert report.allowed_jobs == ()


async def test_a_model_that_invents_ids_is_not_allowed_typed_work() -> None:
    report = await run_entry_test(model(pick_by_id='{"ids": [3, 9]}'))

    assert scores(report) == ALL_RIGHT | {"pick by id": 0}
    assert report.allowed_jobs == ("writing", "answers")
    assert reasons(report, "pick by id")[0] == "case 1: picked ids that were not listed: [9]"


async def test_repeated_and_misordered_ids_fail_and_one_miss_is_let_through() -> None:
    good = GOOD["pick by id"]

    one = await run_entry_test(model(pick_by_id=('{"ids": [3, 1, 1, 5]}', *good[1:])))
    two = await run_entry_test(
        model(pick_by_id=('{"ids": [3, 1, 1, 5]}', '{"ids": [2, 4, 6]}', *good[2:]))
    )

    assert scores(one)["pick by id"] == 7
    assert "typed" in one.allowed_jobs
    assert scores(two)["pick by id"] == 6
    assert "typed" not in two.allowed_jobs
    assert reasons(two, "pick by id") == (
        "case 1: picked an id twice: [3, 1, 1, 5]",
        "case 2: picked [2, 4, 6], not [4, 6, 2]",
    )


async def test_one_wrong_value_fails_the_typed_probe() -> None:
    wrong = '{"title": "Data Engineer", "years": 5, "remote": true}'

    report = await run_entry_test(model(typed=(wrong, *GOOD["typed"][1:])))

    assert scores(report)["typed"] == 7
    assert "typed" not in report.allowed_jobs
    assert reasons(report, "typed") == ("case 1: years was 5, not 4",)


async def test_a_model_that_never_says_none_is_not_allowed_answers() -> None:
    report = await run_entry_test(model(says_none="It uses PostgreSQL."))

    assert scores(report) == ALL_RIGHT | {"says none": 0}
    assert report.allowed_jobs == ("writing", "typed")


async def test_a_model_that_always_says_none_is_not_allowed_answers() -> None:
    report = await run_entry_test(model(stays_inside_the_text="NONE"))

    assert scores(report) == ALL_RIGHT | {"stays inside the text": 0}
    assert report.allowed_jobs == ("writing", "typed")


async def test_answers_from_outside_the_text_fail() -> None:
    copied = " ".join(["The API is written in Rust with the Axum framework."] * 3)
    answers = list(GOOD["stays inside the text"])
    answers[1] = "Port 6379"
    answers[3] = "11 weeks, from 2 sprints"
    answers[5] = copied

    report = await run_entry_test(model(stays_inside_the_text=tuple(answers)))

    assert scores(report)["stays inside the text"] == 5
    assert reasons(report, "stays inside the text") == (
        "case 2: left out 7001: Port 6379",
        "case 4: added a number that is not in the text: 2",
        "case 6: wrote 30 words instead of a short answer",
    )


async def test_a_reworded_line_must_keep_its_facts_and_change_its_words() -> None:
    lines = list(GOOD["keeps every fact"])
    lines[0] = "Moved a dozen jobs to Airflow, which made reports 40% faster."
    lines[1] = "Created 3 services with Go and Postgres, serving 1,200 requests per second."
    lines[2] = "Moved 85 dashboards from Tableau to Grafana in 6 weeks"
    lines[6] = "Closed 430 old tickets and taught 9 staff Jira over 4 months."

    report = await run_entry_test(model(keeps_every_fact=tuple(lines)))

    assert scores(report) == ALL_RIGHT | {"keeps every fact": 4}
    assert report.allowed_jobs == ("answers", "typed")
    first, second, third, fourth = reasons(report, "keeps every fact")
    assert first.startswith("case 1: lost 12: ")
    assert second.startswith("case 2: lost PostgreSQL: ")
    assert third == "case 3: gave the line back without rewording it"
    assert fourth == "case 7: added a number: 4"


async def test_a_model_that_times_out_is_allowed_nothing() -> None:
    report = await run_entry_test(FailingProvider(ModelTimedOut("no reply in 60s")))

    assert scores(report) == dict.fromkeys(GOOD, 0)
    assert [result.errors for result in report.results] == [8] * 5
    assert reasons(report, "typed")[0] == (
        "case 1: the call failed: ModelTimedOut: no reply in 60s"
    )
    assert report.allowed_jobs == ()


async def test_one_failed_call_is_one_failed_case() -> None:
    report = await run_entry_test(FailingProvider(RuntimeError("reset"), "cold storage"))

    # "Cold storage" is in one case of each of the two text probes.
    assert scores(report) == ALL_RIGHT | {"says none": 7, "stays inside the text": 7}
    assert [result.errors for result in report.results] == [0, 0, 1, 1, 0]
    assert report.allowed_jobs == ("writing", "answers", "typed")


async def test_no_more_than_at_once_calls_are_open() -> None:
    class Counting(StubProvider):
        open = 0
        most = 0

        async def complete(self, system: str, user: str, **kwargs: object) -> str:
            self.open += 1
            self.most = max(self.most, self.open)
            await asyncio.sleep(0)
            self.open -= 1
            return await super().complete(system, user)

    provider = Counting(model().responses)

    await run_entry_test(provider, at_once=3)

    assert provider.most == 3
    with pytest.raises(ValueError, match="at_once"):
        await run_entry_test(provider, at_once=0)


def test_the_probes_are_the_agreed_ones() -> None:
    assert [(probe.name, probe.job, probe.needed) for probe in PROBES] == [
        ("typed", "typed", 8),
        ("pick by id", "typed", 7),
        ("says none", "answers", 7),
        ("stays inside the text", "answers", 7),
        ("keeps every fact", "writing", 7),
    ]
    assert all(len(probe.cases) == 8 for probe in PROBES)
    prompts = [case.prompt for probe in PROBES for case in probe.cases]
    assert len(set(prompts)) == len(prompts)
    with pytest.raises(ValueError, match="needed"):
        Probe(name="empty", job="typed", needed=1, system="", cases=())


def test_no_probe_asks_what_the_app_refuses_to_answer() -> None:
    questions = [
        case.prompt.partition("Question: ")[2]
        for probe in PROBES
        if probe.job == "answers"
        for case in probe.cases
    ]

    assert len(questions) == 16
    assert not [question for question in questions if not question or is_refused(question)]


async def test_masking_for_a_cloud_model_leaves_the_probes_alone() -> None:
    inner = model()
    inner.name = "kaggle"

    report = await run_entry_test(protect_provider(inner))

    assert scores(report) == ALL_RIGHT
    sent = {user for _, user in inner.calls}
    assert sent == {case.prompt for probe in PROBES for case in probe.cases}


def test_the_command_prints_the_scores_and_saves_the_report(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    saved = tmp_path / "report.json"
    monkeypatch.setattr(model_entry_test, "build_provider", lambda name: model(says_none="Go"))

    code = model_entry_test.main(["--provider", "kaggle", "--save", str(saved)])

    assert code == 0
    # The call log is turned off only when this runs as a command.
    lines = [line for line in capsys.readouterr().out.splitlines() if "[info" not in line]
    assert len(lines) == 6
    assert lines[0].startswith("pass  typed (typed): 8 of 8, needs 8, ")
    assert lines[2].startswith("FAIL  says none (answers): 0 of 8, needs 7, ")
    assert lines[-1] == "Can be used for: writing, typed"
    report = json.loads(saved.read_text(encoding="utf-8"))
    assert report["allowed_jobs"] == ["writing", "typed"]
    assert len(report["results"][2]["reasons"]) == 8


def test_the_command_exits_1_when_no_job_is_allowed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = FailingProvider(ModelTimedOut("no reply"))
    monkeypatch.setattr(model_entry_test, "build_provider", lambda name: down)

    assert model_entry_test.main(["--provider", "kaggle"]) == 1
    out = capsys.readouterr().out
    assert "8 calls failed" in out
    assert out.endswith("Can be used for: nothing\n")


def test_the_command_stops_before_any_call_when_it_cannot_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def unknown(name: str) -> StubProvider:
        raise LLMError(f"LLM provider {name!r} is unknown")

    monkeypatch.setattr(model_entry_test, "build_provider", unknown)

    assert model_entry_test.main(["--provider", "nope"]) == 2
    assert "'nope' is unknown" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        model_entry_test.main(
            ["--provider", "kaggle", "--save", str(tmp_path / "missing" / "report.json")]
        )
