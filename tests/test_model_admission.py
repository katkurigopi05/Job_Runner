"""Kaggle job admission, with no notebook or model calls."""

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from pydantic import SecretStr

from packages.llm import admission, entry_test, kaggle, prompts
from packages.llm.entry_test import EntryReport, ProbeResult
from packages.llm.provider import LLMError, StubProvider

MODEL = kaggle.QWEN4_MODEL


def report_for(model=MODEL, *, failed="writing", errors=0):
    return EntryReport(
        model=model,
        provider="kaggle",
        results=tuple(
            ProbeResult(
                name=probe.name,
                job=probe.job,
                total=len(probe.cases),
                needed=probe.needed,
                passed=0 if probe.job == failed else probe.needed,
                errors=errors if probe.job == failed else 0,
                seconds=0,
                cases=(
                    (("call_failed",) * errors + ("wrong_value",) * (len(probe.cases) - errors))
                    if probe.job == failed
                    else ("passed",) * probe.needed
                    + ("wrong_value",) * (len(probe.cases) - probe.needed)
                ),
            )
            for probe in entry_test.PROBES
        ),
    )


@pytest.fixture
def report_dir(tmp_path, monkeypatch):
    path = tmp_path / "admission"
    monkeypatch.setattr(admission, "report_directory", lambda: path)
    return path


def test_a_saved_report_changes_each_jobs_verdict(report_dir):
    admission.save_report(report_for())
    assert len(list(report_dir.iterdir())) == 1
    assert admission.verdict(MODEL, "writing") == "failed"
    assert admission.verdict(MODEL, "answers") == "passed"
    assert admission.verdict(MODEL, "typed") == "passed"
    assert admission.verdict(kaggle.QWEN38_MODEL, "writing") == "untested"
    with pytest.raises(LLMError, match=r"Qwen.*did not pass the writing test.*résumés"):
        admission.require(MODEL, "writing")
    admission.require(MODEL, "answers")


def test_untested_is_allowed_and_logged_once(report_dir, caplog, monkeypatch):
    monkeypatch.setattr(admission, "_warned_untested", False)
    admission.require(MODEL, "writing")
    admission.require(MODEL, "answers")
    assert sum("untested" in record.message for record in caplog.records) == 1


@pytest.mark.parametrize("changed", ["model", "identity", "name", "needed", "system", "prompt"])
def test_outdated_reports_are_ignored(report_dir, monkeypatch, changed):
    admission.save_report(report_for())
    if changed == "model":
        path = next(report_dir.iterdir())
        path.write_text(path.read_text().replace(MODEL, kaggle.QWEN38_MODEL))
    elif changed == "identity":
        card = admission.CARDS[MODEL]
        monkeypatch.setitem(admission.CARDS, MODEL, replace(card, identity={"gpu_count": 3}))
    else:
        first, *others = entry_test.PROBES
        if changed == "prompt":
            first_case, *cases = first.cases
            first = replace(first, cases=(replace(first_case, prompt="new prompt"), *cases))
        else:
            first = replace(
                first,
                **{changed: {"name": "new name", "needed": 1, "system": "new system"}[changed]},
            )
        monkeypatch.setattr(entry_test, "PROBES", (first, *others))
    assert admission.verdict(MODEL, "writing") == "untested"


def test_grading_source_change_makes_the_report_untested(report_dir, tmp_path, monkeypatch):
    source = tmp_path / "entry_test.py"
    source.write_bytes(Path(entry_test.__file__).read_bytes())
    monkeypatch.setattr(entry_test, "__file__", str(source))
    admission.save_report(report_for())
    assert admission.verdict(MODEL, "writing") == "failed"

    source.write_bytes(source.read_bytes() + b"\n# grading edit\n")

    assert admission.verdict(MODEL, "writing") == "untested"


async def test_saved_report_contains_only_fixed_case_codes(report_dir):
    address = "synthetic@example.test"
    token = "synthetic-access-token-297"
    probe = next(probe for probe in entry_test.PROBES if probe.name == "says none")

    class ReplyProvider(StubProvider):
        model = MODEL

        async def complete(self, system, user, **kwargs):
            if user == probe.cases[0].prompt:
                return f"{address} {token}"
            return "NONE"

    report = await entry_test.run_entry_test(ReplyProvider(), (probe,))
    admission.save_report(report)
    stored = next(report_dir.iterdir()).read_text()
    assert address not in stored
    assert token not in stored
    assert probe.cases[0].prompt not in stored
    score = json.loads(stored)["report"]["results"][0]
    assert score["passed"] == 7
    assert score["cases"] == ["answered_without_evidence", *(["passed"] * 7)]


@pytest.mark.parametrize("field", ["reasons", "reply", "cases"])
def test_legacy_report_with_reply_is_untested_and_replaced(report_dir, field):
    reply = "synthetic@example.test synthetic-access-token-297"
    report = report_for()
    admission.save_report(report)
    path = next(report_dir.iterdir())
    stored = json.loads(path.read_text())
    stored["report"]["results"][0][field] = [reply]
    path.write_text(json.dumps(stored))

    assert admission.verdict(MODEL, "writing") == "untested"
    admission.save_report(report)
    assert reply not in path.read_text()
    assert admission.verdict(MODEL, "writing") == "failed"


def test_unreadable_report_is_ignored(report_dir):
    admission.save_report(report_for())
    next(report_dir.iterdir()).write_bytes(b"\xff")
    assert admission.verdict(MODEL, "writing") == "untested"


def test_failed_rename_preserves_the_previous_report(report_dir, monkeypatch):
    admission.save_report(report_for())

    def interrupted(*args):
        raise OSError("rename failed")

    monkeypatch.setattr(admission.os, "replace", interrupted)
    with pytest.raises(OSError, match="rename failed"):
        admission.save_report(report_for(failed=None))
    assert len(list(report_dir.iterdir())) == 1
    assert admission.verdict(MODEL, "writing") == "failed"


def test_every_registered_prompt_has_a_job():
    assert {prompt.task for prompt in prompts.REGISTRY} <= admission.TASK_JOBS.keys()


async def test_kaggle_gates_before_submission_and_leaves_probes_ungated(report_dir, monkeypatch):
    provider = kaggle.KaggleProvider(
        model=MODEL,
        connection=kaggle.Connection(
            server_url=SecretStr(
                "https://kkb-production.jupyter-proxy.kaggle.net/k/123/test/proxy"
            ),
            kernel_id=UUID(int=1),
        ),
    )
    provider.model = MODEL
    provider._helper = kaggle.HELPERS[MODEL]
    health = AsyncMock(return_value=kaggle.KaggleStatus(state="ready", detail="Ready"))
    exchange = AsyncMock(return_value={"model": MODEL, "status": "ok", "text": "sample answer"})
    monkeypatch.setattr(provider, "health", health)
    monkeypatch.setattr(provider, "_exchange", exchange)
    monkeypatch.setattr(kaggle, "record", lambda *args, **kwargs: None)
    admission.save_report(report_for())

    with pytest.raises(LLMError, match="did not pass the writing test"):
        await provider.complete(prompts.TAILOR_SYSTEM.text, "a résumé")
    health.assert_not_awaited()
    exchange.assert_not_awaited()
    assert await provider.complete(prompts.CHAT_SYSTEM.text, "a question") == "sample answer"

    class NeverGate:
        def __call__(self, *args):
            pytest.fail("entry test calls must never be gated")

    monkeypatch.setattr(admission, "require", NeverGate())
    result = await entry_test.run_entry_test(provider)
    assert all(probe.errors == 0 for probe in result.results)
