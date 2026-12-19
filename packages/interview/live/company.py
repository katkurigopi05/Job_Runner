"""Select local questions from skills recurring in a company's stored postings."""

from collections import Counter
from collections.abc import Mapping, Sequence

from packages.interview.live import skill_questions
from packages.interview.live.questions import Question, posting_questions
from packages.matching.skill_vocab import find_skills

MEMORY_KEY = "company_questions"


def select_texts(
    postings: Sequence[tuple[str, str]], own_questions: Sequence[str]
) -> tuple[str, ...]:
    covered = {
        skill_questions.RENDERED_SKILLS[text]
        for text in own_questions
        if text in skill_questions.RENDERED_SKILLS
    }
    counts: Counter[str] = Counter()
    for title, description in postings:
        counts.update({skill.label for skill in find_skills(f"{title}\n{description}")})
    eligible = [
        label
        for label in skill_questions.SKILL_LABELS
        if counts[label] >= 2 and label not in covered
    ]
    eligible.sort(key=counts.__getitem__, reverse=True)
    return skill_questions.render_ranked(eligible)


def questions_of(memory: Mapping[str, object]) -> list[Question]:
    raw = memory.get(MEMORY_KEY)
    if not isinstance(raw, list):
        return []
    return posting_questions(
        (
            text
            for text in raw[: skill_questions.MAX_QUESTIONS]
            if isinstance(text, str) and text in skill_questions.RENDERED_SKILLS
        ),
        source="company",
    )
