import pytest

from packages.tailor import targeted
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import parse_text
from packages.tailor.rewrite import vet


@pytest.mark.parametrize("term", ["runtime", "runtimes"])
def test_one_word_of_a_tools_name_is_not_a_target(term: str) -> None:
    resume = parse_text("Projects\nSample Dashboard\n- Built a dashboard for weather reports.")
    plan = targeted.classify(
        resume,
        f"Requirements:\n- Experience with {term} and Docker.",
        linked={"Sample Dashboard": "Docker\nONNX Runtime"},
    )

    assert {target.term for targets in plan.targets.values() for target in targets} == {"Docker"}


def test_a_whole_name_no_table_knows_is_still_a_target() -> None:
    resume = parse_text("Projects\nSample Dashboard\n- Built a dashboard for weather reports.")
    plan = targeted.classify(
        resume,
        "Requirements:\n- Experience with LlamaIndex.",
        linked={"Sample Dashboard": "LlamaIndex\nPython"},
    )

    assert "LlamaIndex" in {t.term for targets in plan.targets.values() for t in targets}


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
