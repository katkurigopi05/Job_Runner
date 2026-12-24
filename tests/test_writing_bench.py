"""Offline tests for the comparison, using fictional résumés and postings."""

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from packages.llm.provider import LLMError, StubProvider
from packages.llm.router import temperature_for
from packages.tailor import writing_bench as bench
from packages.tailor.bullets import tailorable_lines
from packages.tailor.rewrite import tailor_bullets
from packages.tailor.studio import synthesize

KEEP = "Reduced deployment time by 40% with Python scripts."
DROP = "Processed 500 records with PostgreSQL."
SWAP = "Maintained 4 dashboards and 8 pipelines."
INVENT = "Wrote incident summaries with Python."
FAIL = "Tested the parcel service before releases."
AD = "Requirements\n- Python required\n- Temporal preferred\n- Kubernetes preferred"


class Writer(StubProvider):
    name = "scripted"
    model = "fixture-writer"

    async def complete(
        self, system: str, user: str, *, max_tokens: int = 1024, temperature: float = 0
    ) -> str:
        self.calls.append((system, user))
        self.temperatures.append(temperature)
        original = bench.prompt_line(user)
        if FAIL in original:
            raise LLMError("scripted failure")
        for line, answer in {
            KEEP: "Cut deployment time by 40% with Python scripts.",
            DROP: "Processed records.",
            SWAP: "Maintained 8 dashboards and 4 pipelines.",
            INVENT: "Wrote incident summaries with Python, Temporal and Kubernetes.",
        }.items():
            if line in original:
                return answer
        return original


@pytest.fixture
def job() -> bench.Job:
    return bench.Job(
        id="parcel",
        fit="strong",
        resume_id="fictional",
        title="Parcel Engineer",
        company="Example Fable",
        ad=AD,
        original=(
            "Experience",
            "Platform Engineer | Example Fable",
            *(f"- {line}" for line in (KEEP, DROP, SWAP, INVENT, FAIL)),
            "Projects",
            "Parcel Stream",
            "- Used Temporal to replay synthetic parcel scans.",
            "Skills",
            "Python, PostgreSQL",
        ),
        backed=("Python", "Temporal"),
        not_backed=("Kubernetes",),
        project_only=("Temporal",),
    )


async def test_scores_attempted_damage_and_what_was_actually_kept(job: bench.Job) -> None:
    results = await bench.compare((job,), Writer(), call_limit=24)
    ordinary = results.rows[0]
    assert ordinary.mode == "ordinary"
    assert ordinary.lines.changed == 1
    assert ordinary.lines.refused == 3
    assert ordinary.lines.failed == 1
    assert ordinary.lines.unchanged == 5
    # The three refused lines are each asked for twice, and the writer repeats itself.
    assert ordinary.proposals.figures_lost == 2
    assert ordinary.proposals.figures_moved == 4
    assert ordinary.proposals.tools_lost == 2
    assert ordinary.proposals.facts_lost == 2
    assert ordinary.proposals.not_backed == 2
    assert ordinary.proposals.project_only == 2
    assert ordinary.final.figures_kept == 4
    assert ordinary.final.figures_lost == ordinary.final.figures_moved == 0
    assert ordinary.final.tools_lost == ordinary.final.facts_lost == 0
    assert all(row.final.not_backed == row.final.project_only == 0 for row in results.rows)
    assert ordinary.calls == 9
    assert "strong" in bench.render(results)


async def test_runs_side_by_side_give_the_same_rows_in_the_same_order(job: bench.Job) -> None:
    jobs = tuple(replace(job, id=f"parcel-{number}") for number in range(3))
    heard: list[tuple[str, str]] = []
    alone = await bench.compare(jobs, Writer(), call_limit=24)
    together = await bench.compare(
        jobs,
        Writer(),
        call_limit=24,
        parallel=4,
        finished=lambda row: heard.append((row.job.id, row.mode)),
    )

    def timeless(rows: tuple[bench.Result, ...]) -> list[bench.Result]:
        return [replace(row, seconds=0) for row in rows]

    assert timeless(together.rows) == timeless(alone.rows)
    assert sorted(heard) == sorted((row.job.id, row.mode) for row in alone.rows)
    with pytest.raises(ValueError):
        await bench.compare(jobs, Writer(), call_limit=24, parallel=0)


async def test_equal_inputs_and_real_call_budget(
    job: bench.Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    ordinary = AsyncMock(wraps=tailor_bullets)
    studio = AsyncMock(wraps=synthesize)
    monkeypatch.setattr(bench, "tailor_bullets", ordinary)
    monkeypatch.setattr(bench, "synthesize", studio)
    writer = Writer()
    results = await bench.compare((job,), writer, call_limit=1)
    assert {row.mode for row in results.rows} == {"ordinary", "targeted", "editorial"}
    assert all(row.job == job and row.before == results.rows[0].before for row in results.rows)
    expected = bench.Settings(
        "scripted", "fixture-writer", temperature_for("tailor_resume"), 1, True
    )
    assert results.settings == expected
    (plain_call,) = ordinary.await_args_list
    targeted_call, editorial_call = studio.await_args_list
    base = targeted_call.args[0]
    assert base.raw_lines == list(job.original)
    assert base is editorial_call.args[0]
    assert plain_call.args[1] == [line for _, line in tailorable_lines(base)]
    assert plain_call.args[2] == targeted_call.args[2] == editorial_call.args[2] == AD
    assert targeted_call.kwargs["editorial"] is None
    assert editorial_call.kwargs["editorial"] is not None
    assert set(writer.temperatures) == {results.settings.temperature}
    assert sum(row.calls for row in results.rows) == len(writer.calls)
    assert all(row.calls <= 1 for row in results.rows)
    assert results.rows[0].budget_exhausted and results.rows[-1].budget_exhausted
    assert results.rows[0].lines.failed == 0


async def test_backed_term_gained_by_targeted_and_editorial(job: bench.Job) -> None:
    job = replace(
        job,
        original=(
            *job.original[:-2],
            "Parcel Photos",
            "- Built ML pipelines to sort parcel photos.",
            *job.original[-2:],
        ),
        ad="Requirements\n- Machine learning required\n",
        backed=("Machine learning",),
    )
    results = await bench.compare((job,), bench.EchoStub(), call_limit=20)
    ordinary, targeted, editorial = results.rows
    assert ordinary.final.backed_gained == 0
    assert targeted.final.backed_gained == editorial.final.backed_gained == 1
    assert targeted.lines.changed == 1


async def test_packets_are_blind_and_repeatable(job: bench.Job, tmp_path: Path) -> None:
    results = await bench.compare((job,), Writer(), call_limit=24)
    for folder in ("first", "second"):
        bench.write_packets(results, tmp_path / folder, seed=120)
    first, second = tmp_path / "first", tmp_path / "second"
    key = json.loads((first / "key.json").read_text())
    assert set(key[job.id]) == {"A", "B", "C"}
    assert set(key[job.id].values()) == {"ordinary", "targeted", "editorial"}
    packet = (first / f"{job.id}.md").read_text()
    assert (second / "key.json").read_text() == (first / "key.json").read_text()
    assert (second / f"{job.id}.md").read_text() == packet
    assert all(mode not in packet for mode in key[job.id].values())
    assert AD in packet and KEEP in packet
    assert packet.rstrip().endswith("Human review: pending")
    assert all(f"## {letter}\n" in packet for letter in "ABC")


async def test_stub_report_labels_the_harness(job: bench.Job) -> None:
    results = await bench.compare((job,), bench.EchoStub(), call_limit=1)
    assert bench.render(results).splitlines()[0] == (
        "Stub provider run. This tests the harness and says nothing about writing quality."
    )
