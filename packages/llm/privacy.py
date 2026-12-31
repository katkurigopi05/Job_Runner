"""Mask contact identifiers at the shared cloud-provider boundary.

Production callers use ``build_provider``; raw transports are for isolated
transport tests. Mappings live only for one call and never enter a prompt,
log or database. This is contact minimization, not general anonymization:
unknown people's names and identifying employment history are not detected.

Check mode (`protect_provider(..., snapshot=contacts)`) is for text the owner
approved exactly as it will be sent (the live interview's review, briefs 63
and 67). The caller read the contacts once and built the approved text from
them; the wrapper reads none and checks against that same snapshot. The user
prompt is `approved_prompt(fields)`: its keys are the application's words, its
values the approved text. Where masking would change a value it raises
`MaskingWouldChange` instead of rewriting, and the prompt goes out unchanged.
The default, which chat uses, reads the contacts for each call and masks the
whole prompt, as before.
"""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import AsyncGenerator, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar, cast
from urllib.parse import unquote

import structlog
from pydantic import BaseModel
from sqlalchemy import select

from packages.llm.audit import stays_on_machine

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from packages.llm.provider import LLMProvider

log = structlog.get_logger(__name__)

T = TypeVar("T", bound=BaseModel)
#: What may stand before an address's "@": a word character or one of these.
_LOCAL_PUNCTUATION = frozenset(".!#$%&'*+/=?^`{|}~-")
# Horizontal whitespace only: dates and numbers on adjacent lines are not a
# phone. A country prefix or ten digits is required; years/metrics stay facts.
_PHONE = re.compile(
    r"(?<!\w)(?:\+\d(?:[ \t().-]*\d){6,14}|"
    r"(?:\(\d{2,4}\)|\d{2,4})[ \t.-]*\d{3,4}[ \t.-]*\d{3,4})"
    r"(?:[ \t]*(?:ext\.?|x)[ \t]*\d{1,6})?(?![\w\d])",
    re.IGNORECASE,
)
_URL = re.compile(r"(?:https?://|mailto:)[^\s<>\"]+", re.IGNORECASE)


def _in_local_part(char: str) -> bool:
    return char.isalnum() or char == "_" or char in _LOCAL_PUNCTUATION


def _domain_end(text: str, start: int) -> int | None:
    """Read two or more nonempty word/hyphen labels, with dots between them.

    Keep the last complete dotted domain when another dot has no label.
    Each character is visited once; email domains need no regex backtracking.
    """
    cursor, labels = start, 0
    end = None
    while cursor < len(text):
        label_start = cursor
        while cursor < len(text) and (text[cursor].isalnum() or text[cursor] in "_-"):
            cursor += 1
        if cursor == label_start:
            break
        labels += 1
        if labels >= 2:
            end = cursor
        if cursor == len(text) or text[cursor] != ".":
            break
        cursor += 1
    return end


def email_spans(text: str) -> list[tuple[int, int]]:
    """Where addresses stand, left to right: a local part, "@", a dotted domain.

    Read outward from each "@" rather than searched for with one pattern. The
    pattern's local part restarted at every character of a long run with no
    "@" (CodeQL alert #21): 1.5 s on 40,000 characters, and a prompt carries a
    whole posting. Finds exactly what that pattern found
    (`tests/test_cloud_privacy.py` keeps it as the reference).
    """
    spans: list[tuple[int, int]] = []
    taken = 0
    at = text.find("@")
    while at != -1:
        start = at
        while start > taken and _in_local_part(text[start - 1]):
            start -= 1
        end = _domain_end(text, at + 1) if start < at else None
        if end is None:
            at = text.find("@", at + 1)
            continue
        spans.append((start, end))
        taken = end
        at = text.find("@", taken)
    return spans


def phone_spans(text: str) -> list[tuple[int, int]]:
    """Where phone numbers stand: a country prefix, or ten digits or more."""
    return [
        match.span()
        for match in _PHONE.finditer(text)
        if match[0].startswith("+") or len(re.sub(r"\D", "", match[0].split("ext")[0])) >= 10
    ]


@dataclass(frozen=True, repr=False)
class Identifiers:
    """Locally stored contacts; repr must never reveal their values."""

    names: tuple[str, ...] = field(default=(), repr=False)
    emails: tuple[str, ...] = field(default=(), repr=False)
    phones: tuple[str, ...] = field(default=(), repr=False)


async def read_identifiers(session: AsyncSession) -> Identifiers:
    """Read contact columns only, including unselected résumé versions.

    This single-owner application can send any profile/version to a cloud
    task. Read all their contacts, not just the dashboard's selected profile.
    Neither résumé bodies nor profile employment/authorization answers are
    needed to build this dictionary.
    """
    from packages.core.models import Candidate, Profile, Resume, User

    names: set[str] = set()
    emails: set[str] = set()
    phones: set[str] = set()

    def add(target: set[str], value: Any) -> None:
        if isinstance(value, str) and value.strip():
            target.add(value.strip())

    for name, email, alias in await session.execute(
        select(Candidate.name, Candidate.email, Candidate.managed_alias)
    ):
        add(names, name)
        add(emails, email)
        add(emails, alias)
    for email in await session.scalars(select(User.email)):
        add(emails, email)
    name_keys = ("name", "full_name", "first_name", "last_name", "preferred_name")
    email_keys = ("email", "email_address")
    phone_keys = ("phone", "phone_number", "mobile", "mobile_number")
    keys = (*name_keys, *email_keys, *phone_keys)
    for row in await session.execute(
        select(Profile.phone, *(Profile.answers_kv_json[key] for key in keys))
    ):
        add(phones, row[0])
        for key, value in zip(keys, row[1:], strict=True):
            add(names if key in name_keys else emails if key in email_keys else phones, value)
    for contact in await session.scalars(select(Resume.parsed_json["contact"])):
        if isinstance(contact, dict):
            add(names, contact.get("name"))
            add(emails, contact.get("email"))
            add(phones, contact.get("phone"))
    return Identifiers(tuple(sorted(names)), tuple(sorted(emails)), tuple(sorted(phones)))


async def load_identifiers() -> Identifiers:
    from packages.core.db import get_sessionmaker

    async with get_sessionmaker()() as session:
        return await read_identifiers(session)


class Redactor:
    """Reversible contact substitutions with an unguessable per-call prefix."""

    def __init__(self, identifiers: Identifiers) -> None:
        self.prefix = f"[JR_PRIVATE_{secrets.token_hex(8)}_"
        self._originals: dict[str, str] = {}
        self._tokens: dict[str, str] = {}
        words = set(identifiers.names)
        for name in identifiers.names:
            parts = name.split()
            words.update(part for part in parts if len(part) > 1)
            words.add("-".join(parts))
            words.add("_".join(parts))
            words.add("".join(parts))
        # Also cover explicitly known contacts in nonstandard formats.
        words.update(identifiers.emails)
        words.update(identifiers.phones)
        self._json_values = {json.dumps(word, ensure_ascii=True)[1:-1]: word for word in words}
        words.update(self._json_values)
        self._known = (
            re.compile(
                r"(?<!\w)(?:"
                + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
                + r")(?!\w)",
                re.IGNORECASE,
            )
            if words
            else None
        )

    def _token(self, value: str) -> str:
        if value not in self._tokens:
            token = f"{self.prefix}{len(self._tokens)}]"
            self._tokens[value] = token
            self._originals[token] = value
        return self._tokens[value]

    def _mask(self, text: str) -> str:
        pieces, last = [], 0
        for start, end in email_spans(text):
            pieces += [text[last:start], self._token(text[start:end])]
            last = end
        text = "".join([*pieces, text[last:]])

        pieces, last = [], 0
        for start, end in phone_spans(text):
            pieces += [text[last:start], self._token(text[start:end])]
            last = end
        text = "".join([*pieces, text[last:]])
        return self._known.sub(lambda match: self._token(match[0]), text) if self._known else text

    def mask(self, text: str) -> str:
        def url(match: re.Match[str]) -> str:
            original = match[0]
            decoded = original
            for _ in range(3):
                decoded = unquote(decoded)
            # Keep the exact encoded URL for local restoration. Never normalize
            # an unrelated URL, or transmit identifying path/query fragments.
            return self._token(original) if self._mask(decoded) != decoded else original

        return self._mask(_URL.sub(url, text))

    def restore(self, text: str, *, json_value: bool = False) -> str:
        # One substitution pass: inserted originals cannot themselves expand
        # another marker. Only this call's exact markers have any authority.
        from packages.llm.provider import LLMError

        pattern = re.compile("|".join(re.escape(token) for token in self._originals) or r"(?!)")
        if "JR_PRIVATE_" in pattern.sub("", text):
            raise LLMError("Cloud answer contains a damaged privacy placeholder.")

        def original(match: re.Match[str]) -> str:
            value = self._originals[match[0]]
            return self._json_values.get(value, value) if json_value else value

        return pattern.sub(original, text)

    async def restore_stream(self, pieces: AsyncGenerator[str, None]) -> AsyncGenerator[str, None]:
        """Hold incomplete markers even when a transport splits every byte."""
        pending = ""
        starts = ("[JR_PRIVATE_", "JR_PRIVATE_")
        try:
            async for piece in pieces:
                pending += piece
                while pending:
                    at = min((i for start in starts if (i := pending.find(start)) >= 0), default=-1)
                    if at < 0:
                        keep = next(
                            (
                                n
                                for n in range(min(len(pending), max(map(len, starts))), 0, -1)
                                if any(
                                    pending.endswith(start[:n])
                                    for start in starts
                                    if len(start) >= n
                                )
                            ),
                            0,
                        )
                        ready = pending[:-keep] if keep else pending
                        pending = pending[-keep:] if keep else ""
                        if ready:
                            yield ready
                        break
                    if at:
                        yield pending[:at]
                        pending = pending[at:]
                    end = pending.find("]")
                    if end < 0:
                        if len(pending) > len(self.prefix) + 20:
                            self.restore(pending)  # refuse rather than buffering without a bound
                        break
                    yield self.restore(pending[: end + 1])
                    pending = pending[end + 1 :]
            if pending:
                yield self.restore(pending)
        finally:
            await pieces.aclose()


def _walk(value: Any, transform: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return transform(value)
    if isinstance(value, list):
        return [_walk(item, transform) for item in value]
    if isinstance(value, dict):
        return {transform(key): _walk(item, transform) for key, item in value.items()}
    return value


def _guarded_schema[T: BaseModel](schema: type[T], redactor: Redactor) -> type[T]:
    """Adapt the transport's schema without changing vendor JSON handling.

    Defaults/enums/aliases are outbound data too. Restore JSON strings before
    local EmailStr/enum validators, and keep validation errors free of inputs.
    A per-call subclass avoids mutable global state across concurrent requests
    and also works for new transports using the standard schema interface.
    """

    def mask_schema(value: Any) -> Any:
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if key in ("type", "format"):
                    # A profile name such as "String" must not change the
                    # protocol's type/format vocabulary into placeholders.
                    result[key] = item
                elif key in ("default", "const", "enum", "examples"):
                    result[key] = _walk(item, redactor.mask)
                elif key in (
                    "properties",
                    "$defs",
                    "definitions",
                    "patternProperties",
                    "dependentSchemas",
                    "dependentRequired",
                    "mapping",
                ) and isinstance(item, dict):
                    result[key] = {redactor.mask(k): mask_schema(v) for k, v in item.items()}
                else:
                    # JSON Schema keywords are protocol, not profile names.
                    result[key] = mask_schema(item)
            return result
        if isinstance(value, list):
            return [mask_schema(item) for item in value]
        return redactor.mask(value) if isinstance(value, str) else value

    def json_schema(cls: type[Any], /, **kwargs: Any) -> dict[str, Any]:
        return dict(mask_schema(schema.model_json_schema(**kwargs)))

    def validate(cls: type[Any], /, value: Any, **kwargs: Any) -> T:
        from packages.llm.provider import LLMError

        try:
            return schema.model_validate(
                _walk(value, lambda text: redactor.restore(text, json_value=True)), **kwargs
            )
        except ValueError:
            # Pydantic validation errors otherwise include the restored input.
            raise LLMError("Cloud JSON answer failed local privacy guard validation.") from None

    def validate_json(cls: type[Any], /, value: str | bytes | bytearray, **kwargs: Any) -> T:
        from packages.llm.provider import LLMError

        try:
            decoded = json.loads(value)
        except ValueError:
            raise LLMError("Cloud JSON answer failed local privacy guard validation.") from None
        return validate(cls, decoded, **kwargs)

    return cast(
        type[T],
        type(
            schema.__name__,
            (schema,),
            {
                "model_json_schema": classmethod(json_schema),
                "model_validate": classmethod(validate),
                "model_validate_json": classmethod(validate_json),
            },
        ),
    )


class MaskingWouldChange(Exception):
    """Check mode: masking would change an approved prompt, so nothing was sent."""


def approved_prompt(fields: dict[str, str]) -> str:
    """The one serialization check mode sends: a JSON object of approved strings."""
    return json.dumps(fields, ensure_ascii=False)


def _approved_values(user: str) -> tuple[str, ...]:
    """The values of a check-mode prompt, which must be exactly `approved_prompt(...)`.

    Its keys are the application's own words, like the system prompt, so a
    contact named "Answer" does not refuse every prompt. Anything else (a
    duplicate key, other spacing, a value that is not text) is refused: those
    would send words this check never looked at.
    """
    from packages.llm.provider import LLMError

    try:
        fields = json.loads(user)
    except (ValueError, RecursionError):  # nested too deep to parse
        fields = None
    if (
        not isinstance(fields, dict)
        or not all(isinstance(value, str) for value in fields.values())
        or approved_prompt(fields) != user
    ):
        raise LLMError("Cloud call refused: check mode sends only an approved prompt.")
    return tuple(fields.values())


class PrivacyProvider:
    """Wrap a cloud transport once; routing, auditing and budgets stay intact."""

    def __init__(self, inner: LLMProvider, *, snapshot: Identifiers | None = None) -> None:
        self.inner = inner
        self.name = inner.name
        #: Check mode when set: the contacts the approved prompts were built from.
        self.snapshot = snapshot

    @property
    def check(self) -> bool:
        return self.snapshot is not None

    def __getattr__(self, key: str) -> Any:
        return getattr(self.inner, key)

    async def _redactor(self) -> Redactor:
        """A fresh read for each call; in check mode, the caller's snapshot and no read."""
        from packages.llm.provider import LLMError

        try:
            if self.snapshot is not None:
                return Redactor(self.snapshot)
            return Redactor(await self._identifiers())
        except Exception as exc:
            # The kind only: the message could hold a contact.
            log.warning("privacy_guard_refused", kind=type(exc).__name__)
            raise LLMError(
                "Cloud call refused: privacy guard could not read or mask contacts."
            ) from None

    @staticmethod
    async def _identifiers() -> Identifiers:
        """Read twice at most: one lost database connection should not stop an answer."""
        try:
            return await load_identifiers()
        except Exception as exc:
            log.warning("privacy_guard_read_again", kind=type(exc).__name__)
            return await load_identifiers()

    @staticmethod
    def _check_approved(redactor: Redactor, user: str) -> None:
        """Check mode: refuse, rather than rewrite, a prompt whose values masking would change."""
        from packages.llm.provider import LLMError

        values = _approved_values(user)
        try:
            changed = any(redactor.mask(value) != value for value in values)
        except Exception:
            raise LLMError(
                "Cloud call refused: privacy guard could not read or mask contacts."
            ) from None
        if changed:
            raise MaskingWouldChange("Masking would change an approved prompt.")

    async def verify(self, *users: str) -> None:
        """Check mode, before anything is sent: refuse if masking would change any prompt."""
        redactor = await self._redactor()
        for user in users:
            self._check_approved(redactor, user)

    async def _prepare(self, system: str, user: str) -> tuple[Redactor, str, str]:
        from packages.llm.provider import LLMError

        redactor = await self._redactor()
        if self.check:
            # The user prompt is what the owner approved: checked, sent unchanged.
            self._check_approved(redactor, user)
        try:
            # The system prompt is this application's own text, masked as usual.
            masked_system = redactor.mask(system)
            masked_user = user if self.check else redactor.mask(user)
        except Exception:
            raise LLMError(
                "Cloud call refused: privacy guard could not read or mask contacts."
            ) from None
        return redactor, masked_system, masked_user

    async def complete(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> str:
        redactor, system, user = await self._prepare(system, user)
        answer = await self.inner.complete(
            system, user, max_tokens=max_tokens, temperature=temperature
        )
        return redactor.restore(answer)

    async def complete_json(self, system: str, user: str, schema: type[T]) -> T:
        redactor, system, user = await self._prepare(system, user)
        return await self.inner.complete_json(system, user, _guarded_schema(schema, redactor))

    @staticmethod
    def _masked(redactor: Redactor, text: str) -> str:
        from packages.llm.provider import LLMError

        try:
            return redactor.mask(text)
        except Exception:
            raise LLMError(
                "Cloud call refused: privacy guard could not read or mask contacts."
            ) from None

    def _turns(self, redactor: Redactor, turns: Sequence[str]) -> tuple[str, ...]:
        if self.check:
            for turn in turns:
                self._check_approved(redactor, turn)
            return tuple(turns)
        return tuple(self._masked(redactor, turn) for turn in turns)

    async def read_ahead(self, system: str, user: str, turns: Sequence[str]) -> None:
        """Masked like every other call. Without this, `__getattr__` would pass it on as it is."""
        reader = getattr(self.inner, "read_ahead", None)
        if reader is None:
            return
        redactor, system, user = await self._prepare(system, user)
        await reader(system, user, self._turns(redactor, turns))

    async def stream(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
        turns: Sequence[str] | None = None,
    ) -> AsyncGenerator[str, None]:
        from packages.llm.provider import stream_text

        redactor, system, user = await self._prepare(system, user)
        said = None if turns is None else self._turns(redactor, turns)
        pieces = redactor.restore_stream(
            stream_text(
                self.inner,
                system,
                user,
                max_tokens=max_tokens,
                temperature=temperature,
                turns=said,
            )
        )
        try:
            async for piece in pieces:
                yield piece
        finally:
            await pieces.aclose()


def protect_provider(provider: LLMProvider, *, snapshot: Identifiers | None = None) -> LLMProvider:
    """Unknown providers are remote by default, including hosted notebooks.

    `snapshot` asks for check mode against those contacts (see the module
    docstring); an already wrapped provider is re-wrapped with it rather than
    left reading its own.
    """
    if isinstance(provider, PrivacyProvider):
        if snapshot is not None and provider.snapshot is not snapshot:
            return PrivacyProvider(provider.inner, snapshot=snapshot)
        return provider
    # A non-cloud model on somebody else's Ollama host still leaves this
    # machine. Only a loopback daemon qualifies for the local exemption.
    local = stays_on_machine(
        provider.name, getattr(provider, "model", None), getattr(provider, "base_url", "")
    )
    if local:
        return provider
    return PrivacyProvider(provider, snapshot=snapshot)
