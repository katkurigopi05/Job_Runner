"""A plan quotes a line without the list mark it was typed with. Fictional data only."""

import pytest

from tests.test_document_plan import FIGURE, PLAIN, plan, resume


@pytest.mark.parametrize("mark", ["- ", "• ", "* ", "● "])
def test_a_plan_leaves_out_the_mark_and_changes_nothing_else(mark: str) -> None:
    bare = plan(resume(experience=["Engineer | Example Mill", PLAIN, FIGURE]))
    typed = plan(resume(experience=["Engineer | Example Mill", mark + PLAIN, mark + FIGURE]))

    assert typed.lead_with and typed.lead_with == bare.lead_with
    quoted = [source.excerpt for need in typed.top_needs for source in need.sources]
    assert quoted and set(quoted) <= {PLAIN, FIGURE}
