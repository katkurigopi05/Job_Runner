"""What is wrong with an env file, and what the owner changed from the defaults.

Pure: the caller reads the file and the process environment. Nothing here
returns a value from either. A finding names the setting and what it allows, and
a line whose name could itself be a pasted key is given by its number only.
"""

from __future__ import annotations

import ast
import difflib
import io
import re
import types
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from dotenv.parser import parse_stream
from pydantic import TypeAdapter, ValidationError
from pydantic.fields import FieldInfo

from packages.core import config
from packages.core.config import Settings
from packages.core.database_access import async_database_url

DEFAULTS_FILE = "packages/core/config.py"

#: Names other programs read from the same file. Docker Compose reads its own.
READ_BY_OTHERS = frozenset(
    {
        "TEST_DATABASE_URL",
        "GRAFANA_PORT",
        "GRAFANA_DB_USER",
        "GRAFANA_DB_PASSWORD",
        "GRAFANA_DB_NAME",
    }
)
COMPOSE_PREFIX = "COMPOSE_"
#: Real names that do nothing in the file: only the process environment is read.
SHELL_ONLY = frozenset(
    {
        "JOBRUNNER_ENV_FILE",
        "JOBRUNNER_WEB_HOST",
        "JOBRUNNER_WEB_PORT",
        "JOBRUNNER_API",
        "JOBRUNNER_WORKER_CONTROLS_FILE",
        "MAINTENANCE_DATABASE_URL",
        "BACKUP_PG_CONTAINER",
        "CODING_RUNNER",
        "HEADED",
    }
)

#: What `provider._build_provider` can build, and the key each one needs.
PROVIDER_KEYS: Mapping[str, str | None] = {
    "stub": None,
    "ollama": None,
    "ollama_cloud": None,
    "kaggle": None,
    "gemini": "GEMINI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "tokenrouter": "TOKENROUTER_API_KEY",
}
#: The per-task settings also take these, meaning "you choose".
UNPINNED = ("", "auto")
TASK_SETTINGS = ("LLM_TASK_TAILOR", "LLM_TASK_COVER_LETTER", "LLM_TASK_OPEN_ENDED")

NEAREST_CUTOFF = 0.6
MAX_NAME = 48
_NAME = re.compile(r"[A-Z][A-Z0-9_]*|[a-z][a-z0-9_]*")

Kind = Literal["unreadable", "unknown", "duplicate", "refused", "conflict"]


@dataclass(frozen=True)
class Entry:
    """One assignment. `name` is None when the line is not one."""

    line: int
    name: str | None
    value: str = ""


@dataclass(frozen=True)
class Finding:
    kind: Kind
    message: str
    #: Settings only, never text taken from the file.
    settings: tuple[str, ...] = ()
    line: int | None = None

    def text(self) -> str:
        return f"line {self.line}: {self.message}" if self.line else self.message


@dataclass(frozen=True)
class Changed:
    name: str
    default_at: str
    #: Where the value in use comes from: `file` or `shell`.
    source: str


def setting_names() -> tuple[str, ...]:
    return tuple(name.upper() for name in Settings.model_fields)


def read_entries(text: str) -> list[Entry]:
    """The file's assignments, read by the parser the settings themselves use."""
    entries = []
    for binding in parse_stream(io.StringIO(text)):
        blank_lines = len(binding.original.string) - len(binding.original.string.lstrip("\r\n"))
        line = binding.original.line + binding.original.string[:blank_lines].count("\n")
        if binding.error or (binding.key is not None and binding.value is None):
            entries.append(Entry(line, None))
        elif binding.key is not None:
            entries.append(Entry(line, binding.key, binding.value or ""))
    return entries


def check_settings(
    entries: Sequence[Entry], environ: Mapping[str, str] | None = None
) -> list[Finding]:
    """Everything wrong with the file. `environ` is the shell, which wins over it."""
    known = set(setting_names())
    in_file = {
        entry.name.upper(): entry for entry in entries if entry.name and entry.name.upper() in known
    }
    in_shell = {name.upper(): value for name, value in (environ or {}).items()}
    in_use = {name: entry.value for name, entry in in_file.items()} | {
        name: value for name, value in in_shell.items() if name in known
    }
    lines = {name: entry.line for name, entry in in_file.items() if name not in in_shell}
    return [
        *_unreadable(entries),
        *_unknown(entries, known),
        *_duplicates(entries, known),
        *_refused(in_use, lines),
        *_conflicts(in_use),
    ]


def _unreadable(entries: Sequence[Entry]) -> list[Finding]:
    return [
        Finding("unreadable", "this is not NAME=value, so it is ignored.", line=entry.line)
        for entry in entries
        if entry.name is None
    ]


def _unknown(entries: Sequence[Entry], known: set[str]) -> list[Finding]:
    findings = []
    for entry in entries:
        name = (entry.name or "").upper()
        if not name or name in known | READ_BY_OTHERS or name.startswith(COMPOSE_PREFIX):
            continue
        if name in SHELL_ONLY:
            message = f"{name} is read from the shell only, so it does nothing in this file."
            findings.append(Finding("unknown", message, line=entry.line))
            continue
        near = difflib.get_close_matches(name, sorted(known), n=1, cutoff=NEAREST_CUTOFF)
        shown = _shown(entry.name or "", has_neighbour=bool(near))
        hint = f" The nearest is {near[0]}." if near else ""
        message = f"no setting is called {shown}." if shown else "no setting has this name."
        findings.append(Finding("unknown", message + hint, tuple(near), entry.line))
    return findings


def _shown(name: str, *, has_neighbour: bool) -> str | None:
    """The name, or None when it could be a key pasted where a name belongs."""
    looks_like_a_name = len(name) <= MAX_NAME and _NAME.fullmatch(name)
    return name if looks_like_a_name and (has_neighbour or "_" in name) else None


def _duplicates(entries: Sequence[Entry], known: set[str]) -> list[Finding]:
    lines: dict[str, tuple[int, ...]] = {}
    for entry in entries:
        name = (entry.name or "").upper()
        if name in known | READ_BY_OTHERS:
            lines = {**lines, name: (*lines.get(name, ()), entry.line)}
    return [
        Finding(
            "duplicate",
            f"{name} is set on lines {', '.join(map(str, at))}. "
            f"Only line {at[-1]} is used; delete the others.",
            (name,),
        )
        for name, at in lines.items()
        if len(at) > 1
    ]


def _refused(in_use: Mapping[str, str], lines: Mapping[str, int]) -> list[Finding]:
    findings = []
    for name, value in in_use.items():
        field = Settings.model_fields[name.lower()]
        allowed = _allowed_provider(name, value) or _allowed_by_type(field, value)
        if allowed:
            where = "" if name in lines else " It is set in the shell."
            message = f"{name} must be {allowed}.{where}"
            findings.append(Finding("refused", message, (name,), lines.get(name)))
    return findings


def _allowed_provider(name: str, value: str) -> str | None:
    """What a provider setting takes, when `value` is something else."""
    if name == "LLM_PROVIDER":
        choices = tuple(PROVIDER_KEYS)
        accepted = choices
    elif name in TASK_SETTINGS:
        choices = ("auto", *PROVIDER_KEYS)
        accepted = (*choices, *UNPINNED)
    else:
        return None
    return None if value.strip().lower() in accepted else f"one of: {', '.join(choices)}"


def _allowed_by_type(field: FieldInfo, value: str) -> str | None:
    """What the field takes, when it refuses `value`. Pydantic's own text can quote it."""
    try:
        _adapter(field).validate_python(value)
    except ValidationError:
        return describe(field)
    return None


def _adapter(field: FieldInfo) -> TypeAdapter[Any]:
    return TypeAdapter(Annotated[field.annotation, field])


def describe(field: FieldInfo) -> str:
    """What a setting allows, from its declaration alone."""
    kind: Any = field.annotation
    if get_origin(kind) in (Union, types.UnionType):
        kind = next(part for part in get_args(kind) if part is not type(None))
    if get_origin(kind) is Literal:
        return f"one of: {', '.join(map(str, get_args(kind)))}"
    if isinstance(kind, type) and issubclass(kind, Enum):
        return f"one of: {', '.join(str(member.value) for member in kind)}"
    if kind is bool:
        return "true or false"
    if kind in (int, float):
        return ("a whole number" if kind is int else "a number") + _bounds(field)
    pattern = _limit(field, "pattern")
    return f"text that matches {pattern}" if pattern else "text"


def _bounds(field: FieldInfo) -> str:
    low, high = _limit(field, "ge"), _limit(field, "le")
    if low is not None and high is not None:
        return f" from {low} to {high}"
    if low is not None:
        return f", {low} or more"
    return f", {high} or less" if high is not None else ""


def _limit(field: FieldInfo, name: str) -> Any:
    found = (getattr(part, name, None) for part in field.metadata)
    return next((limit for limit in found if limit is not None), None)


def _conflicts(in_use: Mapping[str, str]) -> list[Finding]:
    return [
        *_providers_without_a_key(in_use),
        *_auto_submit_without_a_threshold(in_use),
        *_switches_without_their_other_half(in_use),
    ]


def _providers_without_a_key(in_use: Mapping[str, str]) -> list[Finding]:
    findings = []
    for name in ("LLM_PROVIDER", *TASK_SETTINGS):
        provider = in_use.get(name, "").strip().lower()
        key = PROVIDER_KEYS.get(provider)
        if key and not in_use.get(key):
            message = f"{name} names {provider}, and {key} is not set."
            findings.append(Finding("conflict", message, (name, key)))
    return findings


def _auto_submit_without_a_threshold(in_use: Mapping[str, str]) -> list[Finding]:
    if not _is_on("AUTO_SUBMIT", in_use):
        return []
    try:
        has_threshold = 0 < float(in_use.get("MIN_MATCH_SCORE", "")) <= 1
    except ValueError:
        has_threshold = False
    if has_threshold:
        return []
    message = (
        "AUTO_SUBMIT is on, and MIN_MATCH_SCORE does not set a threshold above 0 and up to 1. "
        "Each profile's own minimum score decides what is submitted; check it on /profile too."
    )
    return [Finding("conflict", message, ("AUTO_SUBMIT", "MIN_MATCH_SCORE"))]


def _switches_without_their_other_half(in_use: Mapping[str, str]) -> list[Finding]:
    findings = []
    if _is_on("CRAWLER_STORE_SEARCH_AREA_ONLY", in_use) and not _is_on("SEARCH_US_ONLY", in_use):
        pair = ("CRAWLER_STORE_SEARCH_AREA_ONLY", "SEARCH_US_ONLY")
        findings.append(
            Finding("conflict", f"{pair[0]} does nothing while {pair[1]} is off.", pair)
        )
    qwen = ("CHAT_QWEN_SEARCH", "CHAT_QWEN_ONLY")
    if _is_on("CHAT_SEMANTIC_CANDIDATES", in_use) and not any(_is_on(n, in_use) for n in qwen):
        message = f"CHAT_SEMANTIC_CANDIDATES needs {qwen[0]} or {qwen[1]} on."
        findings.append(Finding("conflict", message, ("CHAT_SEMANTIC_CANDIDATES", *qwen)))
    backends = {part.strip().lower() for part in in_use.get("NOTIFY_BACKENDS", "").split(",")}
    if "webhook" in backends and not in_use.get("NOTIFY_WEBHOOK_URL"):
        message = "NOTIFY_BACKENDS names webhook, and NOTIFY_WEBHOOK_URL is not set."
        findings.append(Finding("conflict", message, ("NOTIFY_BACKENDS", "NOTIFY_WEBHOOK_URL")))
    return findings


def _is_on(name: str, in_use: Mapping[str, str]) -> bool:
    """The switch as the settings would read it. A refused value counts as off."""
    if name not in in_use:
        return bool(Settings.model_fields[name.lower()].default)
    try:
        return TypeAdapter(bool).validate_python(in_use[name])
    except ValidationError:
        return False


def changed_settings(settings: Settings, shell_names: Sequence[str] = ()) -> list[Changed]:
    """Each setting in use that is not its shipped default."""
    from_shell = {name.upper() for name in shell_names}
    lines = _default_lines()
    return [
        Changed(
            name.upper(),
            f"{DEFAULTS_FILE}:{lines[name]}",
            "shell" if name.upper() in from_shell else "file",
        )
        for name, field in Settings.model_fields.items()
        if _comparable(name, getattr(settings, name))
        != _comparable(name, field.get_default(call_default_factory=True))
    ]


def _comparable(name: str, value: Any) -> Any:
    """Two spellings of one choice are equal: blank and unset, either Postgres driver."""
    if name == "database_url":
        return async_database_url(value)
    plain = value.get_secret_value() if hasattr(value, "get_secret_value") else value
    return None if plain == "" else plain


@lru_cache
def _default_lines() -> dict[str, int]:
    tree = ast.parse(Path(config.__file__).read_text(encoding="utf-8"))
    (settings,) = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Settings"]
    return {
        node.target.id: node.lineno
        for node in settings.body
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
    }
