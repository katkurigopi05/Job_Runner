"""Build the academic CV, untailored or for one posting, and store its PDF.

    make cv                                  the CV with nothing tailored
    make cv posting=<id>                     ordered for the posting; no model asked
    make cv posting=<id> run=1               its bullets rewritten under the guard
    make cv posting=<id> run=1 provider=NAME a provider by name
    make cv resume=<version>                 from that résumé version, not the base

The CV is the profile's base résumé, the owner's CV details file
(`CV_DETAILS_PATH`, copied from seeds/cv_details.example.yaml) and every
repository that is not a fork, private or excluded (`packages/tailor/cv.py`).
With no details file it is the résumé and the repositories.

The PDF is stored under storage/cv/ and attached to nothing: no résumé version
is written, no match or application is touched, and nothing is cached.
Sending it with an application is not built yet.
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import get_settings
from packages.core.db import get_engine, get_sessionmaker
from packages.core.models import Match, Posting, Profile, Project, Resume
from packages.core.storage import get_storage
from packages.llm import quota
from packages.llm import router as llm_router
from packages.llm.provider import build_provider
from packages.matching.embed import get_embedder
from packages.tailor.assemble import render_resume
from packages.tailor.bullets import tailorable_bullets
from packages.tailor.cv import (
    build_cv,
    cv_options,
    layout_warnings,
    order_repositories,
    other_repositories,
)
from packages.tailor.cv_details import CvDetails, CvDetailsError, load_cv_details
from packages.tailor.dispatch import tailor
from packages.tailor.evidence import linked_evidence
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import ParsedResume
from packages.tailor.project_order import wanted as order_wanted
from packages.tailor.project_selection import saved_projects_for
from packages.tailor.publish import apply_rewrites
from packages.tailor.rewrite import BulletRewrite, TailorResult
from packages.tailor.style import ResumeStyle
from packages.tailor.summary import wanted as summary_wanted


def _details() -> CvDetails | None:
    path = get_settings().cv_details_path
    try:
        details = load_cv_details(path)
    except CvDetailsError as exc:
        raise SystemExit(f"the CV details file could not be read: {exc}") from None
    if details is None:
        print(
            f"no CV details file at {path}: the CV is the résumé and the repositories."
            " Copy seeds/cv_details.example.yaml there to add the rest."
        )
        return None
    for warning in layout_warnings(details):
        print(f"details file: {warning}")
    return details


async def _profile(session: AsyncSession, posting: Posting | None) -> Profile:
    if posting is not None:
        match = await session.scalar(select(Match).where(Match.posting_id == posting.id))
        if match is None:
            raise SystemExit("this posting has no match, so no profile to read a résumé from")
        profile = await session.get(Profile, match.profile_id)
    else:
        profile = await session.scalar(
            select(Profile)
            .where(Profile.base_resume_id.is_not(None))
            .order_by(Profile.created_at)
            .limit(1)
        )
    if profile is None:
        raise SystemExit("no profile with a base résumé")
    return profile


async def _resume(session: AsyncSession, profile: Profile, version: int | None) -> Resume:
    if version is None:
        resume = await session.get(Resume, profile.base_resume_id)
    else:
        resume = await session.scalar(
            select(Resume).where(
                Resume.candidate_id == profile.candidate_id, Resume.version == version
            )
        )
    if resume is None or not resume.parsed_json:
        raise SystemExit("that résumé is missing or was never parsed")
    return resume


async def _repositories(
    session: AsyncSession, candidate_id: uuid.UUID, posting_text: str, cv: ParsedResume
) -> list[Project]:
    projects = list(
        (await session.scalars(select(Project).where(Project.candidate_id == candidate_id))).all()
    )
    ranked = (
        await saved_projects_for(
            session,
            candidate_id,
            posting_text,
            limit=len(projects),
            embedder_factory=get_embedder,
        )
        if posting_text.strip() and projects
        else []
    )
    return other_repositories(order_repositories(projects, ranked), cv)


async def _tailored(
    session: AsyncSession,
    cv: ParsedResume,
    candidate_id: uuid.UUID,
    posting_text: str,
    repositories: list[Project],
    provider_name: str | None,
) -> ParsedResume:
    provider = build_provider(provider_name) if provider_name else llm_router.tailor_resume()
    name = getattr(provider, "name", "unknown")
    _, bullets = tailorable_bullets(cv)
    needed = len(bullets) + int(summary_wanted(cv)) + int(order_wanted(cv))
    left = quota.remaining(name)
    if left is not None and left < needed:
        raise SystemExit(f"{name} has {left} calls left today and this needs up to {needed}")

    linked = await linked_evidence(session, candidate_id)
    tailored = await tailor(
        lambda: provider,
        cv,
        posting_text,
        projects=repositories,
        corpus=SourceCorpus.from_resume(cv, linked=linked),
        linked=linked,
    )
    result = tailored.result
    answered = getattr(provider, "answered_by", None) or name
    print(
        f"answered by {answered}: {result.changed_count} rewritten, {result.rejected} refused"
        f" by the guard, {result.unverified} kept unverified, {result.provider_failures}"
        " not answered"
    )
    for reason in tailored.refusals:
        print(f"  not used: {reason}")
    return apply_rewrites(cv, result, posting_text=posting_text)


def _ordered(cv: ParsedResume, posting_text: str) -> ParsedResume:
    """The CV with no rewrite, its skills ordered for the posting as a résumé's are."""
    _, bullets = tailorable_bullets(cv)
    unchanged = TailorResult(bullets=[BulletRewrite(original=b, tailored=b) for b in bullets])
    return apply_rewrites(cv, unchanged, posting_text=posting_text)


async def main(
    posting_id: uuid.UUID | None, *, run: bool, provider_name: str | None, version: int | None
) -> int:
    if run and posting_id is None:
        raise SystemExit("run=1 needs a posting to tailor the CV for")
    details = _details()
    try:
        async with get_sessionmaker()() as session:
            posting = await session.get(Posting, posting_id) if posting_id else None
            if posting_id is not None and posting is None:
                raise SystemExit(f"no posting {posting_id}")
            profile = await _profile(session, posting)
            resume = await _resume(session, profile, version)
            text = (posting.description_raw or "") if posting else ""

            cv = build_cv(ParsedResume.model_validate(resume.parsed_json), details)
            repositories = await _repositories(session, profile.candidate_id, text, cv)
            if run:
                cv = await _tailored(
                    session, cv, profile.candidate_id, text, repositories, provider_name
                )
            elif text:
                cv = _ordered(cv, text)

            style = ResumeStyle(font=get_settings().resume_font)
            rendered = render_resume(cv, repositories, cv_options(style))
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            key = f"cv/{profile.candidate_id}/{posting_id or 'untailored'}-{stamp}.pdf"
            storage = get_storage()
            storage.put(key, rendered.pdf)

            what = f"for {posting.title}" if posting else "untailored"
            print(f"CV {what}, from résumé v{resume.version}")
            print(f"  sections: {', '.join(name for name, lines in cv.sections.items() if lines)}")
            print(f"  other repositories: {len(repositories)}")
            print(f"  pages: {rendered.pages}")
            if rendered.note:
                print(f"  note: {rendered.note}")
            print(f"  stored at {storage.path_for(key)}, attached to nothing")
            return 0
    finally:
        await get_engine().dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("posting_id", type=uuid.UUID, nargs="?")
    parser.add_argument("--run", action="store_true", help="rewrite its bullets for the posting")
    parser.add_argument("--provider", help="a provider by name, instead of the tailoring default")
    parser.add_argument("--resume", type=int, help="a résumé version instead of the base")
    args = parser.parse_args()
    raise SystemExit(
        asyncio.run(
            main(
                args.posting_id,
                run=args.run,
                provider_name=args.provider,
                version=args.resume,
            )
        )
    )
