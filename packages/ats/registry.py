"""Adapter lookup by URL.

Order matters only if two adapters could claim the same URL; today none can.
Adapters register here and nowhere else — adding one is an import and a list
entry.
"""

from __future__ import annotations

from packages.ats.ashby import AshbyAdapter
from packages.ats.base import ATSAdapter, UnsupportedSiteError
from packages.ats.greenhouse import GreenhouseAdapter
from packages.ats.lever import LeverAdapter
from packages.ats.workable import WorkableAdapter

ADAPTERS: list[type[ATSAdapter]] = [
    GreenhouseAdapter,
    LeverAdapter,
    AshbyAdapter,
    WorkableAdapter,
]


def detect_ats(url: str) -> str | None:
    """Name of the ATS behind a URL, or None if nothing claims it."""
    for adapter in ADAPTERS:
        if adapter.matches(url):
            return adapter.name
    return None


def ats_job(url: str) -> tuple[str, str] | None:
    """The ATS and its own id for the job at this URL, however the URL is written."""
    url = url.strip()
    for adapter in ADAPTERS:
        if adapter.matches(url):
            job_id = adapter.external_id(url)
            return (adapter.name, job_id.lower()) if job_id else None
    return None


def adapter_for(url: str) -> ATSAdapter:
    """Instantiate the adapter for a URL.

    Raises:
        UnsupportedSiteError: nothing handles it — maps to `unsupported_site`.
    """
    for adapter in ADAPTERS:
        if adapter.matches(url):
            return adapter()
    raise UnsupportedSiteError(f"no adapter handles {url}")


def adapter_by_name(name: str) -> ATSAdapter:
    """Get an adapter instance by its name."""
    for adapter in ADAPTERS:
        if adapter.name == name:
            return adapter()
    raise UnsupportedSiteError(f"no adapter named {name}")


def supported() -> list[str]:
    """List of supported ATS names."""
    return [adapter.name for adapter in ADAPTERS]
