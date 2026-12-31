"""What a tool's result is cut down to before a model reads it.

Two reasons, and the first is not about size. The model is not on this machine,
and the API answers a screen that is: an application's `review` holds the values
typed into the form, the owner's own answers and the verification code, and a
profile holds the work-authorization and salary answers (§2.2). So a field goes
out because it is named here, and one added to the API later does not.

The second is that a list is read to choose from. Rows are short, and the same
call with `ids` gives everything about the ones chosen.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

Detail = Literal["short", "full"]
Row = Mapping[str, Any]

#: The most rows one call gives in full by id.
MOST_IDS = 10

_MORE = (
    f"Short rows. For everything about some, call again with the same arguments and "
    f"ids=[up to {MOST_IDS} ids from here]."
)

PROFILE_FIELDS = (
    "id",
    "candidate_id",
    "label",
    "base_resume_id",
    "min_match_score",
    "auto_submit",
    "target_seniority",
    "max_required_experience_years",
)
CANDIDATE_FIELDS = ("id", "name")

_APPLICATION_FIELDS = (
    "id",
    "candidate_id",
    "profile_id",
    "url",
    "ats",
    "status",
    "failure_reason",
    "tailored_resume_id",
    "outcome",
    "outcome_at",
    "created_at",
    "updated_at",
)
_MATCH_FIELDS = (
    "id",
    "posting_id",
    "title",
    "location",
    "url",
    "score",
    "personalized_score",
    "decision",
    "closed",
    "first_seen_at",
    "last_seen_at",
    "matched_terms",
    "missing_terms",
    "excluded_by",
    "eligibility",
    "compensation",
)
_POSTING_FIELDS = (
    "id",
    "title",
    "company",
    "location",
    "url",
    "country_code",
    "state_code",
    "is_remote",
    "locations_json",
    "ats_type",
    "external_id",
    "published_at",
    "first_seen_at",
    "closed_at",
)
_JOB_FIELDS = ("posting_id", "title", "company", "location", "url", "evidence")
_COMPARED_FIELDS = ("requested", "answered_by", "resume_id", "changed", "rejected", "error")

#: How `graph_rag` writes one shared technology in a job's evidence.
_SHARED_SKILL = re.compile(r"→ ([^←→]{1,80}) ← direct job requirement")


def pick(row: Row, fields: Sequence[str]) -> dict[str, Any]:
    return {field: row.get(field) for field in fields}


def _stated(row: dict[str, Any]) -> dict[str, Any]:
    """The row without what is empty. A false or a zero is an answer and stays."""
    return {name: value for name, value in row.items() if value not in (None, "", [], {})}


# --------------------------------------------------------------------------
# Applications
# --------------------------------------------------------------------------


def questions(review: Row) -> list[dict[str, Any]]:
    """The employer's open questions in their own words (§2.4)."""
    return [
        {
            "key": asked["key"],
            "question": asked["question"],
            "kind": asked["kind"],
            "options": [option["label"] for option in asked.get("options") or []],
        }
        for asked in review.get("unanswered") or []
    ]


def _review(review: Row) -> dict[str, Any]:
    readiness = review.get("readiness") or {}
    return {
        **_stated(
            {
                "reason": review.get("reason"),
                "fill_rate": review.get("fill_rate"),
                "skipped": [field.get("label") for field in review.get("skipped") or []],
                "readiness": _stated(pick(readiness, ("score", "ready", "summary", "blockers"))),
                "cover_letter": review.get("cover_letter"),
                "resume_pinned": review.get("resume_pinned"),
                "tailoring_comparison": [
                    _stated(pick(side, _COMPARED_FIELDS))
                    for side in review.get("tailoring_comparison") or []
                ],
            }
        ),
        "unanswered": questions(review),
        "fields_filled": len(review.get("filled") or []),
        "left_out": (
            "the answers on the form and the résumé's line changes: the owner sees them on /review"
        ),
    }


def outcome_of_a_step(application: Row) -> dict[str, Any]:
    """An application after something was done to it: where it stands now."""
    if "error" in application:
        return {"error": application["error"]}
    return pick(application, _APPLICATION_FIELDS)


def application_full(application: Row) -> dict[str, Any]:
    review = application.get("review")
    job, match = application.get("job") or {}, application.get("match") or {}
    return {
        **pick(application, _APPLICATION_FIELDS),
        **_stated(
            {
                "title": job.get("title") or match.get("title"),
                "company": job.get("company"),
                "match_score": match.get("score"),
            }
        ),
        "review": _review(review) if review else None,
    }


def application_short(application: Row) -> dict[str, Any]:
    job, match = application.get("job") or {}, application.get("match") or {}
    title = job.get("title") or match.get("title")
    return _stated(
        {
            "id": application["id"],
            "status": application["status"],
            "title": title,
            "company": job.get("company"),
            # The link is what names a job nothing else does.
            "url": None if title and job.get("company") else application.get("url"),
            "failure_reason": application.get("failure_reason"),
            "outcome": application.get("outcome"),
            "open_questions": len((application.get("review") or {}).get("unanswered") or [])
            or None,
            "updated_at": _day(application.get("updated_at")),
        }
    )


# --------------------------------------------------------------------------
# Jobs
# --------------------------------------------------------------------------


def _day(moment: str | None) -> str | None:
    return moment[:10] if moment else None


def _amount(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def _pay(stated: Row | None) -> str | None:
    """The posting's own figures on one line. None when it states no pay."""
    low, high = (stated or {}).get("minimum"), (stated or {}).get("maximum")
    if stated is None or (low is None and high is None):
        return None
    if low is not None and high is not None and low != high:
        amount = f"{_amount(low)}-{_amount(high)}"
    elif low is not None:
        amount = _amount(low) if high is not None else f"from {_amount(low)}"
    else:
        amount = f"up to {_amount(high or 0)}"
    period = f" a {stated['period']}" if stated.get("period") else ""
    return f"{amount} {stated.get('currency') or ''}".strip() + period


def match_full(match: Row) -> dict[str, Any]:
    return {**pick(match, _MATCH_FIELDS), "company": match.get("employer")}


def match_short(match: Row) -> dict[str, Any]:
    eligibility = match.get("eligibility") or {}
    return _stated(
        {
            "posting_id": match["posting_id"],
            "title": match.get("title"),
            "company": match.get("employer"),
            "location": match.get("location"),
            "pay": _pay(match.get("compensation")),
            # Always said: silence would read as "no restrictions" (§18).
            "sponsorship": eligibility.get("sponsorship") or "unstated",
            "citizenship": eligibility.get("citizenship") or "unstated",
            "last_seen_at": _day(match.get("last_seen_at")),
            "decision": match.get("decision"),
            "excluded_by": match.get("excluded_by"),
            "closed": match.get("closed") or None,
        }
    )


def posting_full(posting: Row) -> dict[str, Any]:
    return pick(posting, _POSTING_FIELDS)


def posting_short(posting: Row) -> dict[str, Any]:
    return _stated(
        {
            "id": posting["id"],
            "title": posting.get("title"),
            "company": posting.get("company"),
            "location": posting.get("location"),
            "is_remote": posting.get("is_remote"),
            "published_at": _day(posting.get("published_at")),
            "closed_at": _day(posting.get("closed_at")),
        }
    )


def job_full(job: Row) -> dict[str, Any]:
    return pick(job, _JOB_FIELDS)


def job_short(job: Row) -> dict[str, Any]:
    skills = dict.fromkeys(_SHARED_SKILL.findall(job.get("evidence") or ""))
    return _stated(
        {**pick(job, ("posting_id", "title", "company", "location")), "skills": [*skills]}
    )


# --------------------------------------------------------------------------
# Résumés
# --------------------------------------------------------------------------


def contact_found(contact: Row | None) -> list[str]:
    """Which contact details a résumé has, and not what they are."""
    return [name for name in ("name", "email", "phone", "links") if (contact or {}).get(name)]


# --------------------------------------------------------------------------
# A list
# --------------------------------------------------------------------------


def listing(
    key: str,
    rows: Sequence[Row],
    *,
    row_id: str,
    short: Callable[[Row], dict[str, Any]],
    full: Callable[[Row], dict[str, Any]],
    detail: Detail,
    ids: Sequence[str] | None,
) -> dict[str, Any]:
    """The rows in their own order: short, in full, or in full for `ids` alone."""
    if ids:
        chosen = [row for row in rows if row[row_id] in ids]
        found = {row[row_id] for row in chosen}
        missing = [value for value in ids if value not in found]
        listed: dict[str, Any] = {key: [full(row) for row in chosen], "detail": "full"}
        return {**listed, "not_in_this_list": missing} if missing else listed
    if detail == "full":
        return {key: [full(row) for row in rows], "detail": "full"}
    return {key: [short(row) for row in rows], "detail": "short", "more": _MORE}
