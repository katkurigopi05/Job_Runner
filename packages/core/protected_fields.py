"""Provider-free field names whose answers come verbatim from the profile."""

#: CLAUDE.md §2.2 and the salary fields in packages/ats/answers.py::VERBATIM_KEYS.
PROTECTED_FIELDS = frozenset(
    {
        "work_auth",
        "work_authorization",
        "employment_history",
        "employment",
        "salary_expectation",
        "sponsorship",
        "needs_sponsorship",
    }
)


def is_protected(field: str) -> bool:
    """Match protected ATS field names, including suffixed variants."""
    normalized = field.strip().lower().replace("-", "_").replace(" ", "_")
    return any(protected in normalized for protected in PROTECTED_FIELDS)
