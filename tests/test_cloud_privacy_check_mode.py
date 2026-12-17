"""The privacy wrapper's check mode (brief 63): refuse, never rewrite, an approved prompt.

The default mode, which chat uses, is held by `test_cloud_privacy.py` and
must not change; the last tests here check it is still the default.
"""

from __future__ import annotations

import pytest

from packages.llm import privacy
from packages.llm.provider import LLMError, StubProvider

NAME = "Alex Morgan"


class Remote(StubProvider):
    name = "example_cloud"
    model = "synthetic-model"

    async def complete(self, system, user, **kwargs):
        self.calls.append((system, user))
        return "ok"


class Reads:
    def __init__(self) -> None:
        self.count = 0
        self.names = [NAME]

    async def __call__(self) -> privacy.Identifiers:
        self.count += 1
        return privacy.Identifiers(names=tuple(self.names))


@pytest.fixture
def reads(monkeypatch) -> Reads:
    counter = Reads()
    monkeypatch.setattr(privacy, "load_identifiers", counter)
    return counter


def _checked() -> tuple[privacy.PrivacyProvider, Remote]:
    inner = Remote()
    wrapped = privacy.protect_provider(inner, check=True)
    assert isinstance(wrapped, privacy.PrivacyProvider) and wrapped.check
    return wrapped, inner


async def test_check_mode_refuses_a_prompt_masking_would_change(reads):
    wrapped, inner = _checked()

    with pytest.raises(privacy.MaskingWouldChange):
        await wrapped.complete("Review this.", f'{{"answer": "{NAME} led it."}}')

    assert inner.calls == []


async def test_check_mode_sends_an_unchanged_prompt_exactly(reads):
    wrapped, inner = _checked()
    user = '{"answer": "[name] led it."}'

    assert await wrapped.complete(f"Review {NAME}'s style.", user) == "ok"

    [(system, sent)] = inner.calls
    assert sent == user  # the approved prompt, byte for byte
    assert NAME not in system  # the application's own text is still masked


async def test_verify_refuses_before_anything_is_sent(reads):
    wrapped, inner = _checked()

    await wrapped.verify('{"answer": "fine"}', '{"answer": "also fine"}')
    with pytest.raises(privacy.MaskingWouldChange):
        await wrapped.verify('{"answer": "fine"}', f'{{"answer": "{NAME}"}}')

    assert inner.calls == []


async def test_check_mode_reads_the_contacts_once(reads):
    wrapped, inner = _checked()
    await wrapped.verify('{"answer": "one"}')
    reads.names.append("Auburn Juniper")  # added after the check

    for n in range(3):
        await wrapped.complete("Review this.", f'{{"answer": "Answer {n} with Auburn Juniper"}}')

    assert reads.count == 1 and len(inner.calls) == 3


async def test_an_unreadable_contact_list_still_blocks_in_check_mode(monkeypatch):
    async def broken() -> privacy.Identifiers:
        raise RuntimeError("database down")

    monkeypatch.setattr(privacy, "load_identifiers", broken)
    wrapped, inner = _checked()

    with pytest.raises(LLMError):
        await wrapped.verify('{"answer": "fine"}')
    assert inner.calls == []


async def test_default_mode_still_masks_and_reads_for_each_call(reads):
    inner = Remote()
    wrapped = privacy.protect_provider(inner)
    assert isinstance(wrapped, privacy.PrivacyProvider) and not wrapped.check

    await wrapped.complete("Review this.", f"{NAME} led it.")
    await wrapped.complete("Review this.", f"{NAME} led it.")

    assert all(NAME not in user and "JR_PRIVATE_" in user for _, user in inner.calls)
    assert reads.count == 2


def test_check_is_asked_for_explicitly_and_rewraps_a_default_wrapper():
    inner = Remote()
    default = privacy.protect_provider(inner)
    checked = privacy.protect_provider(default, check=True)

    assert isinstance(checked, privacy.PrivacyProvider) and checked.check
    assert checked.inner is inner
    assert privacy.protect_provider(checked) is checked
    assert privacy.protect_provider(checked, check=True) is checked
    assert privacy.protect_provider(default) is default
