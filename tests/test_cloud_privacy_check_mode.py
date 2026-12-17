"""The privacy wrapper's check mode (briefs 63 and 67): refuse, never rewrite, an
approved prompt, checked against the caller's contact snapshot.

The default mode, which chat uses, is held by `test_cloud_privacy.py` and must
not change; the last tests here check it is still the default.
"""

from __future__ import annotations

import pytest

from packages.llm import privacy
from packages.llm.provider import LLMError, StubProvider

NAME = "Alex Morgan"
SNAPSHOT = privacy.Identifiers(names=(NAME,))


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


def _checked(snapshot: privacy.Identifiers = SNAPSHOT) -> tuple[privacy.PrivacyProvider, Remote]:
    inner = Remote()
    wrapped = privacy.protect_provider(inner, snapshot=snapshot)
    assert isinstance(wrapped, privacy.PrivacyProvider) and wrapped.check
    return wrapped, inner


def _prompt(**fields: str) -> str:
    return privacy.approved_prompt(fields)


async def test_check_mode_refuses_a_value_masking_would_change(reads):
    wrapped, inner = _checked()

    with pytest.raises(privacy.MaskingWouldChange):
        await wrapped.complete("Review this.", _prompt(answer=f"{NAME} led it."))

    assert inner.calls == []


async def test_check_mode_sends_an_approved_prompt_exactly(reads):
    wrapped, inner = _checked()
    user = _prompt(answer="[name] led it.\nIt worked.", question="What changed?")

    assert await wrapped.complete(f"Review {NAME}'s style.", user) == "ok"

    [(system, sent)] = inner.calls
    assert sent == user  # the approved prompt, byte for byte
    assert NAME not in system  # the application's own text is still masked


@pytest.mark.parametrize("owner", ["Jordan Answer", "Jordan Question"])
async def test_the_prompt_s_keys_are_never_checked(reads, owner):
    """Review 66, finding 3: a contact word that matches a key refuses nothing."""
    wrapped, inner = _checked(privacy.Identifiers(names=(owner,)))
    user = _prompt(answer="I compared two queue designs.", question="Which was simpler?")

    await wrapped.verify(user)
    await wrapped.complete("Review the answer to the question.", user)

    assert inner.calls[0][1] == user


@pytest.mark.parametrize(
    "user",
    [
        "Alex led it.",  # not JSON
        '["fine"]',  # not an object
        '{"answer": 1}',  # a value that is not text
        '{"answer":"fine"}',  # not the one serialization
        '{"answer": "Alex Morgan", "answer": "fine"}',  # a duplicate key hides a value
    ],
)
async def test_check_mode_sends_only_the_one_approved_serialization(reads, user):
    wrapped, inner = _checked()

    with pytest.raises(LLMError):
        await wrapped.verify(user)
    with pytest.raises(LLMError):
        await wrapped.complete("Review this.", user)

    assert inner.calls == []


DEEP = 100_000  # past the json parser's recursion limit


@pytest.mark.parametrize(
    "user",
    [
        '{"answer":' * DEEP + '"x"' + "}" * DEEP,  # nested objects
        '{"answer": ' + "[" * DEEP + "]" * DEEP + "}",  # a value nested inside
    ],
    ids=["objects", "value"],
)
async def test_a_prompt_too_deep_to_parse_gets_the_same_refusal(reads, user):
    """Review 72, note 1 (brief 75): a RecursionError is refused like any other prompt."""
    wrapped, inner = _checked()
    refusal = "Cloud call refused: check mode sends only an approved prompt."

    with pytest.raises(LLMError) as checked:
        await wrapped.verify(user)
    with pytest.raises(LLMError) as sent:
        await wrapped.complete("Review this.", user)

    assert str(checked.value) == str(sent.value) == refusal
    assert checked.value.__cause__ is None  # no parser frame rides along
    assert inner.calls == []


async def test_verify_refuses_before_anything_is_sent(reads):
    wrapped, inner = _checked()

    await wrapped.verify(_prompt(answer="fine"), _prompt(answer="also fine"))
    with pytest.raises(privacy.MaskingWouldChange):
        await wrapped.verify(_prompt(answer="fine"), _prompt(answer=NAME))

    assert inner.calls == []


async def test_check_mode_reads_no_contacts_and_keeps_its_snapshot(reads):
    """Review 66, finding 2: a contact added mid-batch changes nothing it checks."""
    wrapped, inner = _checked()
    reads.names.append("Auburn Juniper")

    for n in range(3):
        await wrapped.complete("Review this.", _prompt(answer=f"Answer {n} with Auburn Juniper"))

    assert reads.count == 0 and len(inner.calls) == 3
    assert all("Auburn Juniper" in user for _system, user in inner.calls)


async def test_default_mode_still_masks_and_reads_for_each_call(reads):
    inner = Remote()
    wrapped = privacy.protect_provider(inner)
    assert isinstance(wrapped, privacy.PrivacyProvider) and not wrapped.check

    await wrapped.complete("Review this.", f"{NAME} led it.")
    await wrapped.complete("Review this.", f'{{"answer": "{NAME} led it."}}')

    assert all(NAME not in user and "JR_PRIVATE_" in user for _, user in inner.calls)
    assert reads.count == 2


def test_check_is_asked_for_with_a_snapshot_and_rewraps_a_default_wrapper():
    inner = Remote()
    default = privacy.protect_provider(inner)
    checked = privacy.protect_provider(default, snapshot=SNAPSHOT)

    assert isinstance(checked, privacy.PrivacyProvider) and checked.snapshot is SNAPSHOT
    assert checked.inner is inner
    assert privacy.protect_provider(checked) is checked
    assert privacy.protect_provider(checked, snapshot=SNAPSHOT) is checked
    other = privacy.Identifiers(names=("Auburn Juniper",))
    assert privacy.protect_provider(checked, snapshot=other).snapshot is other
    assert privacy.protect_provider(default) is default
