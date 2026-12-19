"""Explicit posting evidence arrives on normal refreshes."""

import json

import pytest
from sqlalchemy import select

from packages.core.models import Company, Posting
from packages.crawler.crawl import _store
from packages.crawler.extract import AshbyExtractor


def ashby(**evidence):
    body = json.dumps(
        {"jobs": [{"id": "1", "title": "Intern", "location": "Austin, TX", **evidence}]}
    )
    return AshbyExtractor().parse(body, "acme")[0]


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("FullTime", "full_time"),
        ("PartTime", "part_time"),
        ("Contract", "contract"),
        ("Intern", "internship"),
        (None, None),
        (["Contract", "FullTime"], None),
    ],
)
def test_ashby_employment_evidence(label, expected):
    assert ashby(employmentType=label).employment_type == expected


def test_office_and_false_remote_are_not_onsite():
    assert ashby(isRemote=False).work_arrangement is None


async def test_label_only_change_partial_refresh_and_authoritative_removal(db_session):
    company = Company(name="Acme")
    db_session.add(company)
    await db_session.flush()

    old = ashby(workplaceType="OnSite", employmentType="Contract")
    new = ashby(workplaceType="Hybrid", employmentType="FullTime")
    bare = ashby()
    assert old.content_hash != new.content_hash
    await _store(db_session, company, [old], us_only=False)
    change = await _store(db_session, company, [new], us_only=False)
    assert len(change.updated) == 1
    await _store(db_session, company, [bare], us_only=False, partial=True)
    query = select(Posting.work_arrangement, Posting.employment_type).where(
        Posting.company_id == company.id
    )
    assert (await db_session.execute(query)).one() == ("hybrid", "full_time")
    await _store(db_session, company, [bare], us_only=False)
    assert (await db_session.execute(query)).one() == (None, None)
