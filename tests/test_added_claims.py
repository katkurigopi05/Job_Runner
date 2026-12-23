"""A rewrite may swap a word for another. It may not say more than the line did.

The lines come from Qwen4's run on the fictional writing set, 2026-12-22. The
guard was on and let every one of `ADDED` through.
"""

from __future__ import annotations

import time

import pytest

from packages.llm.provider import StubProvider
from packages.tailor import facts
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import parse_text
from packages.tailor.rewrite import tailor_bullet, vet
from packages.tailor.scope import enlarges

CONTRACT = "Expanded contract testing to cover 18 partner integration paths."
ALERTS = "Used Prometheus to shorten median alert triage by 35%."
ROLLBACK = "Improved deployment rollback documentation after a failed release."
REACT = "Added React components covering 7 inventory workflows."
XGBOOST = "Trained XGBoost baselines and reduced validation error by 14%."
ANOMALY = "Used scikit-learn to prototype anomaly scoring with field technicians."
APIS = "Built Python APIs for a warehouse reservation service backed by PostgreSQL."

ADDED = [
    (
        CONTRACT,
        "Expanded contract testing to cover 18 partner integration paths, ensuring system "
        "reliability across all used integrations.",
    ),
    (ALERTS, "Used Prometheus to build alerts that shortened median alert triage by 35%."),
    (
        ROLLBACK,
        "Improved deployment rollback documentation after a failed release, helping service "
        "owners validate the rollback process.",
    ),
    (REACT, "Added React components covering 7 inventory workflows, reviewed for accessibility."),
    (REACT, "Added React components covering 7 inventory workflows used in review."),
    (
        "Added data quality checks that flagged 22 recurring feed errors.",
        "Added data quality checks on records that flagged 22 recurring feed errors used by "
        "technicians.",
    ),
    (
        ANOMALY,
        "Used scikit-learn to prototype anomaly scoring with field technicians to identify "
        "errors in service records.",
    ),
    (
        "Checked 240 records against independent measurement sheets.",
        "Checked 240 records against independent measurement sheets to verify data quality.",
    ),
    (
        APIS,
        "Designed and built Python APIs for a warehouse reservation service backed by PostgreSQL.",
    ),
    (
        XGBOOST,
        "Trained XGBoost models and reduced validation error by 14% against baseline performance.",
    ),
    (
        "Used Airflow to refresh features for 6 equipment families.",
        "Used Airflow to automate the refresh of features across 6 equipment families.",
    ),
    (
        "Updated Git onboarding exercises for 12 incoming student developers.",
        "Updated and streamlined Git onboarding exercises for 12 incoming student developers.",
    ),
    (
        "Recorded interval coverage across 30 sample regimes.",
        "Recorded and analyzed interval coverage across 30 sample regimes.",
    ),
]

#: Rewordings from the same run that say the same thing.
SAME = [
    (
        "Added Redis caching to stock lookups, cutting peak read latency by 40%.",
        "Added Redis caching to stock lookups, reducing peak read latency by 40%.",
    ),
    (
        "Used Temporal to retry simulated parcel transfers after worker restarts.",
        "Used Temporal to retry simulated parcel transfers following worker restarts.",
    ),
    (
        "Added data quality checks that flagged 22 recurring feed errors.",
        "Added data quality checks that identified 22 recurring feed errors.",
    ),
    (
        "Used TypeScript to build a control panel for an inventory simulator.",
        "Built a control panel in TypeScript for an inventory simulator.",
    ),
    (
        "Used R and Bayesian modeling to study changes in simulated wetland counts.",
        "Used R and Bayesian modeling to analyze changes in simulated wetland counts.",
    ),
    (
        "Used Go to move nightly invoice validation into a queue worker.",
        "Used Go to migrate nightly invoice validation into a queue worker.",
    ),
    (
        "Wrote 15 pytest tests for date boundaries and overlapping bookings.",
        "Wrote 15 pytest tests covering date boundaries and overlapping bookings.",
    ),
    (
        "Used Quarto to publish an offline workbook with invented examples.",
        "Used Quarto to publish an offline workbook containing invented examples.",
    ),
    (
        "Built Linux maintenance jobs for hosts that process document scans.",
        "Built Linux maintenance automation for hosts processing document scans.",
    ),
    (
        "Used Velero to back up namespaces in a local cluster.",
        "Used Velero to back up namespaces within a local cluster.",
    ),
    (
        "Built a practice scheduling app with Svelte.",
        "Built a practice scheduling app using Svelte.",
    ),
]


@pytest.mark.parametrize(("original", "candidate"), ADDED)
def test_a_line_that_says_more_than_its_source_is_named(original: str, candidate: str) -> None:
    assert enlarges(original, candidate)


@pytest.mark.parametrize(("original", "candidate"), SAME)
def test_a_swapped_word_is_not_an_added_claim(original: str, candidate: str) -> None:
    assert not enlarges(original, candidate)


def test_a_backed_tool_may_still_be_added() -> None:
    """§2.1: a keyword the résumé's shared sections back may be worked in. `vet` judges it."""
    assert not enlarges(
        XGBOOST, "Trained XGBoost baselines in Python and reduced validation error by 14%."
    )


@pytest.mark.parametrize(
    ("original", "candidate"),
    [
        (APIS, APIS.replace("PostgreSQL", "PostgreSQL (Postgres)")),
        (
            "Wrote 15 pytest tests for bookings.",
            "Wrote 15 automated tests in pytest for bookings.",
        ),
        (
            "Maintained Kubernetes deployments for an archive.",
            "Maintained Kubernetes (K8s) deployments for an archive.",
        ),
        (
            "Built Python data pipelines for forecasts.",
            "Built Python data pipelines (ETL) for forecasts.",
        ),
    ],
)
def test_a_second_name_for_the_same_thing_adds_nothing(original: str, candidate: str) -> None:
    assert not enlarges(original, candidate)


def test_what_the_entrys_own_evidence_says_is_not_added() -> None:
    """§2.1: a linked repository backs its project's bullets, in its words and no others."""
    line = "Built backend applications for the web."
    evidence = "Widget: Python web services for customers."
    served = "Built backend applications and web services for the web."

    assert enlarges(line, served)
    assert not enlarges(line, served, evidence)
    assert enlarges(line, "Built reliable backend applications for the web.", evidence)


def test_a_practice_the_line_does_not_show_is_added() -> None:
    assert enlarges("Checked bookings by hand.", "Checked bookings by hand and automated tests.")


FOCUS = "Fixed keyboard focus problems reported during accessibility reviews."


@pytest.mark.parametrize(
    ("original", "candidate"),
    [
        (FOCUS, "Reviewed and " + FOCUS[0].lower() + FOCUS[1:]),
        (FOCUS, FOCUS.replace("Fixed", "Fixed and reviewed")),
        (FOCUS, FOCUS.replace("Fixed", "Reviewed and repaired")),
    ],
)
def test_a_noun_of_the_line_is_not_a_second_thing_done(original: str, candidate: str) -> None:
    """Qwen4's second run: "reviews" let "Reviewed" through."""
    assert any("reviewed" in reason for reason in enlarges(original, candidate))


@pytest.mark.parametrize(
    ("original", "candidate"),
    [
        ("Designed and built a parcel index.", "Designed and developed a parcel index."),
        ("Fixed and tested the depot form.", "Tested and fixed the depot form."),
        ("Helped design and build a scanner.", "Designed and built a scanner with help."),
    ],
)
def test_two_things_done_may_still_be_two(original: str, candidate: str) -> None:
    assert not any("as a second thing" in reason for reason in enlarges(original, candidate))


@pytest.mark.parametrize(
    ("original", "candidate", "lost"),
    [
        ("Wrote 15 pytest tests for bookings.", "Wrote 15 tests for bookings.", ("pytest",)),
        ("Cleaned readings with pandas.", "Cleaned the readings.", ("pandas",)),
        ("Wrote 15 pytest tests for bookings.", "Wrote 15 tests in pytest for bookings.", ()),
    ],
)
def test_a_tool_written_in_lowercase_is_not_dropped(
    original: str, candidate: str, lost: tuple[str, ...]
) -> None:
    """The same run turned "15 pytest tests" into "15 tests", and Skills did not list pytest."""
    assert facts.dropped(original, candidate) == lost


SIMULATOR = "Tested Python scripts for the parcel simulator."
PARSER = "Built a Python parser for depot manifests."
MANIFESTS = "Kubernetes deployment manifests."


@pytest.mark.parametrize(
    ("original", "candidate", "evidence", "word"),
    [
        (SIMULATOR, SIMULATOR.replace("Tested", "Deployed"), "", "deployed"),
        (
            "Designed and tested Python scripts for a parcel simulator.",
            "Designed and deployed Python scripts for a parcel simulator.",
            "",
            "deployed",
        ),
        (PARSER, PARSER[:-1] + " and deployed it.", MANIFESTS, "deployed"),
        (
            "Built a parser for deployment manifests.",
            "Built a parser for manifests and deployed it.",
            "",
            "deployed",
        ),
        ("Helped test the scanner.", "Helped deploy the scanner.", "", "deploy"),
        ("Worked on the parcel index.", "Built the parcel index.", "", "built"),
    ],
)
def test_other_work_than_the_line_says_is_named(
    original: str, candidate: str, evidence: str, word: str
) -> None:
    """Codex's review 242: one verb for another passed a count of added words."""
    assert any(repr(word) in reason for reason in enlarges(original, candidate, evidence))


@pytest.mark.parametrize(
    ("original", "candidate", "evidence"),
    [
        ("Built a parcel index in Go.", "Developed a parcel index in Go.", ""),
        ("Cut load time from 9s to 4s.", "Reduced load time from 9s to 4s.", ""),
        ("Checked 240 records by hand.", "Verified 240 records by hand.", ""),
        ("Handled deployment of the depot site.", "Deployed the depot site.", ""),
        ("Used Playwright to exercise the form.", "Used Playwright to test the form.", ""),
        ("Built manifests for the depot.", "Built deployment manifests for the depot.", MANIFESTS),
        (
            "Maintained an offline inventory simulator.",
            "Maintained an inventory simulator that ran offline.",
            "",
        ),
    ],
)
def test_the_same_work_in_another_word_adds_nothing(
    original: str, candidate: str, evidence: str
) -> None:
    assert not enlarges(original, candidate, evidence)


@pytest.mark.parametrize(
    ("original", "candidate"),
    [
        ("The simulator did not store addresses.", "The simulator did store addresses."),
        (
            "Built an exporter that never logged names and did not store addresses.",
            "Built an exporter that never logged names and did store addresses.",
        ),
        ("Built an exporter that only copied rows.", "Built an exporter that copied rows."),
        ("Moved the site overnight.", "Moved the site without downtime."),
    ],
)
def test_a_not_is_neither_dropped_nor_added(original: str, candidate: str) -> None:
    assert enlarges(original, candidate)


@pytest.mark.parametrize(
    ("original", "candidate"),
    [
        ("Moved the site with no downtime.", "Migrated the site without downtime."),
        (
            "Wrote checks so bookings never overlapped.",
            "Wrote checks that prevented overlapping bookings.",
        ),
        (
            "Worked without manual steps and without downtime.",
            "Worked without manual steps or downtime.",
        ),
    ],
)
def test_a_not_may_be_said_another_way(original: str, candidate: str) -> None:
    assert not enlarges(original, candidate)


@pytest.mark.parametrize(
    ("line", "backed"),
    [
        ("Built data pipelines that only copied readings into an archive.", False),
        ("Built data pipelines that extracted readings into an archive.", False),
        ("Built data pipelines that copied readings without transforming them.", False),
        ("Built data pipelines that cleaned readings for an archive.", True),
    ],
)
def test_a_pipeline_that_only_copies_is_not_etl(line: str, backed: bool) -> None:
    corpus = SourceCorpus.from_texts(f"Experience\n- {line}")
    named = line.replace("data pipelines", "data pipelines (ETL)")

    accepted, _, _ = vet(line, named, corpus, fabrication_guard=True)

    assert accepted is backed


#: Codex's second review (248): untrue lines the first version kept.
KEPT_WRONGLY = [
    (PARSER, PARSER[:-1] + " and deployment.", MANIFESTS),
    (
        "I did not archive depot labels and removed depot notes.",
        "I did archive depot labels and removed depot notes.",
        "",
    ),
    ("I scheduled weekly parcel reports.", "I automated weekly parcel reports.", ""),
    ("I checked parcel labels for codes.", "I audited parcel labels for codes.", ""),
    ("I tuned the retry limit for imports.", "I raised the retry limit for imports.", ""),
    ("I logged parcel records after imports.", "I purged parcel records after imports.", ""),
    (
        "I tested the parcel exporter and deployed the parcel importer.",
        "I deployed the parcel exporter and tested the parcel importer.",
        "",
    ),
    ("I never fixed parcel labels with delays.", "I resolved parcel labels without delays.", ""),
    ("I led the testing of the exporter.", "I led the rollout of the exporter.", ""),
]


@pytest.mark.parametrize(("original", "candidate", "evidence"), KEPT_WRONGLY)
def test_what_the_second_review_found_is_refused(
    original: str, candidate: str, evidence: str
) -> None:
    assert enlarges(original, candidate, evidence)


@pytest.mark.parametrize(
    ("original", "candidate"),
    [
        ("I did not fix depot label errors.", "I never fixed depot label errors."),
        ("I tested the parcel import form.", "I ran tests on the parcel import form."),
        ("I ran load tests on the import form.", "I load tested the import form."),
        ("I led the depot migration.", "I oversaw the depot migration."),
        ("Designed and built a parcel index.", "Built and designed a parcel index."),
        (
            "Tested the exporter and fixed the importer.",
            "Fixed the importer and tested the exporter.",
        ),
        ("Improved load time by 40%.", "Reduced load time by 40%."),
    ],
)
def test_what_the_second_review_found_honest_is_kept(original: str, candidate: str) -> None:
    assert not enlarges(original, candidate)


@pytest.mark.parametrize(
    ("original", "candidate"),
    [
        (
            "The batch process could retry failed uploads.",
            "The batch process retried failed uploads.",
        ),
        ("Wrote a tool that can export 4 reports.", "Wrote a tool that exports 4 reports."),
        ("Built a queue able to hold 90 jobs.", "Built a queue holding 90 jobs."),
    ],
)
def test_what_could_be_done_is_not_said_to_be_done(original: str, candidate: str) -> None:
    assert enlarges(original, candidate)


@pytest.mark.parametrize(
    ("original", "candidate"),
    [
        ("Repaired a barcode scanner.", "Fixed a barcode scanner."),
        (
            "Removed duplicate records after each import.",
            "Deleted duplicate records after every import.",
        ),
        ("Revised the invoice form after the pilot.", "Updated the invoice form after the pilot."),
        ("Started weekly reviews of delays.", "Began weekly reviews of delays."),
        ("Tested shipment labels every Friday.", "Tested shipment labels each Friday."),
    ],
)
def test_an_honest_opening_verb_is_not_read_as_a_name(original: str, candidate: str) -> None:
    corpus = SourceCorpus.from_texts(f"Experience\n- {original}")

    accepted, reason, _ = vet(original, candidate, corpus, fabrication_guard=True)

    assert accepted, reason


@pytest.mark.parametrize("opening", ["Deployed", "Migrated", "Archived", "Logged"])
def test_a_new_opening_verb_is_still_judged(opening: str) -> None:
    line = "Tested the invoice form after the pilot."

    assert enlarges(line, line.replace("Tested", opening))


def test_a_long_line_is_read_quickly() -> None:
    """A model's answer is not trusted to be short. The slow part grew with its square."""
    long = "I did " + "not archive " * 2_000

    started = time.perf_counter()
    enlarges(long, long.replace("not archive", "archive", 1))

    assert time.perf_counter() - started < 1.0


class Says(StubProvider):
    def __init__(self, answer: str) -> None:
        super().__init__()
        self.answer = answer

    async def complete(self, system: str, user: str, **_: object) -> str:  # type: ignore[override]
        return self.answer


@pytest.mark.parametrize("enforced", [True, False])
async def test_ordinary_tailoring_is_held_to_it(
    enforced: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refused with the guard on, kept and listed as unverified with it off."""
    monkeypatch.setattr("packages.tailor.rewrite.guard_enforced", lambda _=None: enforced)
    original, candidate = ADDED[3]
    corpus = SourceCorpus.from_texts(f"Experience\n- {original}\n- Fixed accessibility reviews.")

    rewrite = await tailor_bullet(Says(candidate), original, "React and accessibility", corpus)

    if enforced:
        assert rewrite.tailored == original and rewrite.guard_refused
    else:
        assert rewrite.tailored == candidate
        assert any("accessibility" in reason for reason in rewrite.unverified)


@pytest.mark.parametrize("linked", [True, False])
async def test_ordinary_tailoring_reads_the_entrys_own_evidence(
    linked: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without it, a line of a linked project loses words its repository backs."""
    monkeypatch.setattr("packages.tailor.rewrite.guard_enforced", lambda _=None: True)
    line = "Built backend applications for the web."
    served = "Built backend applications and web services for the web."
    resume = parse_text(f"Jordan Example\nProjects\nWidget\n- {line}\n- Wrote web services tests.")
    says = {"Widget": "Widget: Python web services for customers."} if linked else {}
    corpus = SourceCorpus.from_resume(resume, linked=says)

    rewrite = await tailor_bullet(Says(served), f"- {line}", "Web services", corpus)

    assert (served in rewrite.tailored) is linked
