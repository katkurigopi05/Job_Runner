"""The fixed, vetted wording shared by posting and company questions."""

from packages.interview.live import protected
from packages.matching.skill_vocab import SKILLS

MAX_QUESTIONS = 3
TEMPLATES = (
    "How would you decide when {skill} fits a new project?",
    "What would you test before rolling out a change that uses {skill}?",
    "How would you investigate a reliability problem involving {skill}?",
    "How would you compare {skill} with another approach for a new project?",
    "What would you monitor after introducing {skill} into a system?",
    "How would you reduce the risk of a change that uses {skill}?",
)

SKILL_LABELS = tuple(
    label
    for label in dict.fromkeys(skill.label for skill in SKILLS)
    if all(
        protected.doubtful_reason(template.format(skill=label)) is None for template in TEMPLATES
    )
)
RENDERED_SKILLS = {
    template.format(skill=label): label for label in SKILL_LABELS for template in TEMPLATES
}


def render_ranked(labels: list[str]) -> tuple[str, ...]:
    return tuple(
        template.format(skill=skill)
        for skill, template in zip(labels[:MAX_QUESTIONS], TEMPLATES, strict=False)
    )
