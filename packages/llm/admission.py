"""Persist Kaggle entry reports and enforce the jobs they qualify a model for."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from packages.core.config import get_settings
from packages.llm import entry_test
from packages.llm.cards import CARDS
from packages.llm.entry_test import EntryReport, Job
from packages.llm.provider import LLMError

Verdict = Literal["passed", "failed", "untested"]

TASK_JOBS: dict[str, Job] = {
    "assistant": "answers",
    "classify_inbound_email": "typed",
    "interview": "answers",
    "interview_coach": "answers",
    "tailor_resume": "writing",
    "write_cover_letter": "writing",
}

_JOB_USES: dict[Job, str] = {
    "writing": "résumés or cover letters",
    "answers": "answering questions",
    "typed": "structured tasks",
}
_log = logging.getLogger(__name__)
_warning_lock = Lock()
_warned_untested = False


class _SavedReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    identity: dict[str, object]
    probes_hash: str
    report: EntryReport


def report_directory() -> Path:
    settings = get_settings()
    directory = settings.kaggle_admission_dir
    if directory is None:
        directory = Path(settings.storage_root) / "model-admission"
    return directory.expanduser()


def _report_path(model: str) -> Path:
    filename = hashlib.sha256(model.encode()).hexdigest()
    return report_directory() / f"{filename}.json"


def _probes_hash() -> str:
    data = [
        (probe.name, probe.job, probe.needed, probe.system, [case.prompt for case in probe.cases])
        for probe in entry_test.PROBES
    ]
    fingerprint = hashlib.sha256(Path(entry_test.__file__).read_bytes())
    fingerprint.update(json.dumps(data, ensure_ascii=False).encode())
    return fingerprint.hexdigest()


def load_report(model: str) -> EntryReport | None:
    card = CARDS.get(model)
    if card is None:
        return None
    try:
        saved = _SavedReport.model_validate_json(_report_path(model).read_bytes())
        fingerprint = _probes_hash()
    except (OSError, ValidationError):
        return None
    if (
        saved.report.model != model
        or saved.identity != card.identity
        or saved.probes_hash != fingerprint
        or any(probe.errors for probe in saved.report.results)
    ):
        return None
    return saved.report


def save_report(report: EntryReport) -> None:
    if report.model is None or any(probe.errors for probe in report.results):
        return
    card = CARDS[report.model]
    saved = _SavedReport(identity=dict(card.identity), probes_hash=_probes_hash(), report=report)
    path = _report_path(report.model)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as temp:
            temporary_path = Path(temp.name)
            temp.write(saved.model_dump_json(indent=2, exclude={"report": {"allowed_jobs"}}) + "\n")
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            with suppress(FileNotFoundError):
                temporary_path.unlink()


def _verdict(report: EntryReport | None, job: Job) -> Verdict:
    if report is None:
        return "untested"
    return "passed" if job in report.allowed_jobs else "failed"


def verdict(model: str, job: Job) -> Verdict:
    return _verdict(load_report(model), job)


def verdicts(model: str) -> dict[Job, Verdict]:
    report = load_report(model)
    return {job: _verdict(report, job) for job in entry_test.JOBS}


def require(model: str, job: Job) -> None:
    global _warned_untested
    result = verdict(model, job)
    if result == "failed":
        raise LLMError(
            f"{CARDS[model].label} did not pass the {job} test, so it is not used for "
            f"{_JOB_USES[job]}."
        )
    if result == "untested":
        with _warning_lock:
            if not _warned_untested:
                _warned_untested = True
                _log.warning("Allowing Kaggle jobs for models with untested entry reports.")
