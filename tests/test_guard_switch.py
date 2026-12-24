"""The dashboard's switch for the fabrication guard, and what it must not mix up."""

from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from apps.api.main import app
from apps.worker import apply_job
from packages.core.config import get_settings
from packages.llm.provider import StubProvider
from packages.tailor import batch, compare, guard_switch
from packages.tailor.cache import tailoring_key
from packages.tailor.guard import SourceCorpus
from packages.tailor.rewrite import guard_enforced, tailor_bullet

LINE = "Built backend services in Python."
INVENTED = "Built backend services in Python and Kafka."


@pytest.fixture
def switch(tmp_path, monkeypatch):
    """As the owner's processes run: no setting in the environment, `.env` says on."""
    monkeypatch.delenv(guard_switch.SETTING)
    monkeypatch.setattr(guard_switch, "switch_path", lambda: tmp_path / "storage" / "guard.json")
    monkeypatch.setattr(get_settings(), "tailor_fabrication_guard", True)
    return tmp_path / "storage" / "guard.json"


@pytest.fixture
async def dashboard():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        yield client


def key() -> str | None:
    return tailoring_key(
        source_resume_id=uuid.UUID(int=1),
        content_hash="posting",
        projects=None,
        provider="stub",
        model=None,
    )


async def rewrite() -> str:
    provider = StubProvider({"Original bullet:": INVENTED})
    result = await tailor_bullet(provider, LINE, "", SourceCorpus.from_texts(LINE))
    return result.tailored


@pytest.mark.parametrize("setting", [True, False])
def test_until_it_is_used_the_setting_decides(switch, monkeypatch, setting):
    monkeypatch.setattr(get_settings(), "tailor_fabrication_guard", setting)
    assert guard_enforced() is setting


async def test_switching_changes_the_next_rewrite_with_nothing_restarted(switch):
    assert await rewrite() == LINE
    guard_switch.save(False)
    assert await rewrite() == INVENTED
    guard_switch.save(True)
    assert await rewrite() == LINE


def test_the_switch_outranks_the_settings_file_both_ways(switch, monkeypatch):
    monkeypatch.setattr(get_settings(), "tailor_fabrication_guard", False)
    guard_switch.save(True)
    assert guard_enforced() is True


@pytest.mark.parametrize("text", ["", "{", "[]", "{}", '{"on": "no"}', '{"on": 0}'])
def test_a_choice_that_cannot_be_read_counts_as_on(switch, monkeypatch, text):
    monkeypatch.setattr(get_settings(), "tailor_fabrication_guard", False)
    switch.parent.mkdir(exist_ok=True)
    switch.write_text(text)
    assert guard_enforced() is True


def test_a_setting_given_to_the_process_wins(switch, monkeypatch):
    """A benchmark started with the guard on measures it on, whatever is switched."""
    guard_switch.save(False)
    monkeypatch.setenv(guard_switch.SETTING, "true")
    assert guard_enforced() is True


async def test_one_tailoring_keeps_the_setting_it_started_with(switch):
    guarded = key()

    @guard_switch.keeps_guard
    async def tailoring() -> tuple[str | None, str, str | None]:
        before = key()
        guard_switch.save(False)
        return before, await rewrite(), key()

    assert await tailoring() == (guarded, LINE, guarded)
    assert await rewrite() == INVENTED
    assert key() != guarded


@pytest.mark.parametrize(
    "function",
    [apply_job._tailor, batch.run, compare.tailor_with, compare.compare_tailorings],
)
def test_everything_that_stores_a_tailoring_keeps_one_setting(function):
    assert function.__code__ is guard_switch.keeps_guard(rewrite).__code__


async def test_the_dashboard_reads_and_switches_it(switch, dashboard):
    assert (await dashboard.get("/tailoring/guard")).json() == {"on": True, "fixed": False}
    changed = await dashboard.put("/tailoring/guard", json={"on": False})
    assert changed.json() == {"on": False, "fixed": False}
    assert guard_enforced() is False


@pytest.mark.parametrize("body", [{}, {"on": "false"}, {"on": 0}, {"on": True, "more": 1}])
async def test_only_a_plain_yes_or_no_switches_it(switch, dashboard, body):
    assert (await dashboard.put("/tailoring/guard", json=body)).status_code in (400, 422)
    assert not switch.exists()


async def test_a_fixed_setting_is_said_and_not_switched(switch, dashboard, monkeypatch):
    monkeypatch.setenv(guard_switch.SETTING, "true")
    assert (await dashboard.get("/tailoring/guard")).json() == {"on": True, "fixed": True}
    refused = await dashboard.put("/tailoring/guard", json={"on": False})
    assert refused.json()["error"]["code"] == "invalid_state"
    assert not switch.exists()
