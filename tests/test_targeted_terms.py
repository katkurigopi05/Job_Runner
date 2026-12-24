import pytest

from packages.tailor import targeted
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import parse_text
from packages.tailor.rewrite import vet


@pytest.mark.parametrize("term", ["runtime", "runtimes"])
def test_repository_prose_does_not_make_an_ordinary_noun_a_target(term: str) -> None:
    resume = parse_text("Projects\nSample Dashboard\n- Built a dashboard for weather reports.")
    plan = targeted.classify(
        resume,
        f"Requirements:\n- Experience with {term} and Docker.",
        linked={"Sample Dashboard": "Built with Docker for several runtimes."},
    )

    assert {target.term for targets in plan.targets.values() for target in targets} == {"Docker"}


@pytest.mark.parametrize(
    ("original", "candidate", "accepted"),
    [
        (
            "Stored forecasts in Azure SQL.",
            "Stored forecasts in Microsoft Azure SQL.",
            True,
        ),
        ("Stored forecasts in Azure SQL.", "Stored forecasts in Azure SQL and AWS.", False),
        ("Stored forecasts in Azure.", "Stored forecasts in Microsoft Fabric.", False),
        (
            "Stored forecasts in Azure SQL.",
            "Stored forecasts in Microsoft Azure SQL and Microsoft Fabric.",
            False,
        ),
    ],
)
def test_guard_requires_support_for_the_complete_product_name(
    original: str, candidate: str, accepted: bool
) -> None:
    resume = parse_text(
        f"Projects\nForecast Notebook\n- {original}\n\nSkills\nMicrosoft Fabric, AWS"
    )
    corpus = SourceCorpus.from_resume(resume)

    allowed, reason, _ = vet(original, candidate, corpus, fabrication_guard=True)

    assert allowed is accepted, reason
