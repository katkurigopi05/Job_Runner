import pytest

from packages.matching.asked_title import asked_title, has_title


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        (
            "Is Okta hiring a Senior Financial Analyst, AI Transformation?",
            "Senior Financial Analyst, AI Transformation",
        ),
        (
            "Software Quality Engineer I, Devices positions at Abbott Laboratories",
            "Software Quality Engineer I, Devices",
        ),
        ("Looking for Corporate FP&A Manager roles in San Francisco", "Corporate FP&A Manager"),
        (
            "Is Acme hiring a senior financial analyst, AI transformation?",
            "senior financial analyst, AI transformation",
        ),
        ("SDE jobs", None),
        ("senior data engineer roles", None),
        ("Is Acme hiring a senior data engineer?", None),
        ("Which jobs ground LLM answers on company documents?", None),
        ("Is Acme hiring someone to build data pipelines?", None),
        ("Is Acme hiring an engineer who builds APIs?", None),
        ("Looking for jobs that involve system design", None),
        ("Looking for people to build data pipelines in Python roles", None),
        (
            "Are there client-facing technical architect positions in San Francisco helping "
            "enterprise software vendors build custom platform integrations?",
            None,
        ),
        ("Any openings in Seattle?", None),
        ("Is Acme hiring " + "(" * 100_000 + "?", None),
        ("Looking for " + " roles in " * 20_000 + "Seattle", None),
    ],
)
def test_asked_title(question, expected):
    assert asked_title(question) == expected


@pytest.mark.parametrize(
    ("asked", "title", "matches"),
    [
        ("Senior Analyst, AI Transformation", "Sr. Analyst - AI Transformation (Remote)", True),
        ("Engineer I", "Engineer II", False),
        ("Engineer, Level 2", "Engineer, Level 3", False),
        ("AI Analyst", "Retail Analyst", False),
        ("Head of Research and Development", "Head, Research & Development", True),
    ],
)
def test_has_title(asked, title, matches):
    assert has_title(asked, title) is matches
