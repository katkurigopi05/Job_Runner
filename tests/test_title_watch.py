import pytest

from packages.matching.it_titles import is_it_role
from packages.matching.title_watch import LISTED, key, reason_to_read


def test_titles_use_the_published_groups():
    assert len(LISTED) == 74
    assert reason_to_read("Senior Data Analyst", "Prepare weekly dashboards.") is None
    assert reason_to_read("Agentic Commerce Strategist", "Plan an online checkout.") == (
        "new kind of title"
    )
    assert reason_to_read("Principal Engineer - Steam Turbine", "Inspect steam seals.") == (
        "not on the list"
    )


def test_distinct_technical_skills_can_skip_review():
    assert reason_to_read("AI Engineer", "Build with Python, SQL, and Docker.") is None
    assert reason_to_read("AI Engineer", "Python, Python, Docker, Excel, and NLP.")
    assert reason_to_read("AI Counsel", "Python, SQL, and Docker.") == "not on the list"
    assert reason_to_read("Agentic Marketing Lead", "Python, SQL, and Docker.") == (
        "new kind of title"
    )


@pytest.mark.parametrize(
    "title",
    [
        "AI Product Manager",
        "Senior Product Manager, Agentic Platform",
        "Forward Deployed Product Manager",
        "Director of Product Management, AI Infrastructure",
    ],
)
def test_a_product_manager_is_never_read_and_never_exported(title):
    assert reason_to_read(title, "Write prompts and run evaluations.") is None
    assert not is_it_role(title)


def test_a_technical_program_manager_is_not_a_product_manager():
    assert reason_to_read("Technical Program Manager, AI Infrastructure", "Plan work.") == (
        "new kind of title"
    )


def test_verdict_key_uses_title_and_full_description():
    assert len(key("Invented Engineer", "Read this.")) == 64
    assert key("Invented Engineer", "Read this.") == key("Invented Engineer", "Read this.")
    assert key("Invented Engineer", "Read this.") != key("Invented Engineer", "Read more.")
    assert key("Invented Engineer", "Read this.") != key("Invented Analyst", "Read this.")
