"""API and queue contracts for an owner-submitted careers link."""

from __future__ import annotations

import uuid
from ipaddress import IPv6Address, IPv6Network, ip_address
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from packages.core.schemas import ErrorDetail

VERIFY_CAREERS_CORRECTION_TASK_KIND = "verify_careers_correction"

_NAT64 = IPv6Network("64:ff9b::/96")


def public_address(address: str) -> bool:
    parsed = ip_address(address)
    if isinstance(parsed, IPv6Address) and parsed.ipv4_mapped is not None:
        parsed = parsed.ipv4_mapped
    if isinstance(parsed, IPv6Address) and parsed in _NAT64:
        return False
    return parsed.is_global and not parsed.is_multicast


def public_url_host(url: str) -> str:
    """Validate the URL without resolving DNS, which belongs to the worker."""
    parsed = urlsplit(url)
    host = parsed.hostname
    if parsed.scheme not in ("http", "https") or not host or parsed.username is not None:
        raise ValueError("Enter a public HTTP(S) URL without credentials.")
    host = host.rstrip(".")
    try:
        allowed = public_address(host)
    except ValueError:
        allowed = "." in host and not host.endswith((".localhost", ".local", ".internal"))
    if not allowed:
        raise ValueError("Enter a public HTTP(S) URL.")
    return host


class CompanyListQuery(BaseModel):
    q: str | None = None
    limit: int = Field(25, ge=1, le=100)
    offset: int = Field(0, ge=0, le=2**63 - 1)


class CompanySummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    domain: str | None
    careers_url: str | None


class CompanyListOut(BaseModel):
    items: list[CompanySummaryOut]
    next_offset: int | None


class CareersCorrectionIn(BaseModel):
    careers_url: HttpUrl

    @field_validator("careers_url")
    @classmethod
    def validate_destination(cls, url: HttpUrl) -> HttpUrl:
        public_url_host(str(url))
        return url


class CareersCorrectionOut(BaseModel):
    id: uuid.UUID
    candidate_url: HttpUrl
    status: Literal["pending", "verified", "failed"]
    error: ErrorDetail | None


class CompanyCareersOut(CompanySummaryOut):
    correction: CareersCorrectionOut | None


class VerifyCareersCorrectionTask(BaseModel):
    company_id: uuid.UUID
    attempt_id: uuid.UUID
