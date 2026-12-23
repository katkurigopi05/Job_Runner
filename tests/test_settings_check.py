"""What the env file check finds, and that no value ever leaves it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from apps.cli.main import run
from packages.core.config import ENV_FILE_VARIABLE, Settings, get_settings
from packages.core.settings_check import (
    PROVIDER_KEYS,
    Finding,
    changed_settings,
    check_settings,
    describe,
    read_entries,
)

ROOT = Path(__file__).resolve().parent.parent
SECRET = "sk-Planted9SecretValue"
#: The shape `make vault-key` prints. Alone on a line it parses as a name.
#: Put together here, so that no key is written in the repository.
FERNET = "zPlantedKey0" + "fake" * 7 + "fak="
TOKEN_AS_NAME = "FAKE_TOKEN_X7"


def _check(text: str, environ: dict[str, str] | None = None) -> list[Finding]:
    return check_settings(read_entries(text), environ)


def _kinds(text: str) -> list[str]:
    return [finding.kind for finding in _check(text)]


@pytest.fixture
def env_file(monkeypatch, tmp_path):
    """Write an env file, and make the command read it and nothing else."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)

    def write(text: str | bytes) -> Path:
        path = tmp_path / "fictional.env"
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        monkeypatch.setenv(ENV_FILE_VARIABLE, str(path))
        get_settings.cache_clear()
        return path

    yield write
    get_settings.cache_clear()


def test_the_shipped_example_has_nothing_wrong() -> None:
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert _check(example) == []


@pytest.mark.parametrize(
    ("typed", "meant"),
    [
        ("GEMINI_KEY", "GEMINI_API_KEY"),
        ("LLM_PROVDER", "LLM_PROVIDER"),
        ("crawler_min_delay", "CRAWLER_MIN_DELAY_S"),
    ],
)
def test_a_misspelled_name_is_reported_by_line_and_known_hint(typed: str, meant: str) -> None:
    (finding,) = _check(f"\n# a comment\n{typed}={SECRET}\n")
    assert (finding.kind, finding.line, finding.settings) == ("unknown", 3, (meant,))
    assert typed not in finding.message and meant in finding.message


def test_a_name_only_the_shell_reads_is_said_to_do_nothing_here() -> None:
    (finding,) = _check("JOBRUNNER_WEB_PORT=3001\n")
    assert "shell only" in finding.message


def test_a_setting_set_twice_names_the_line_that_is_used() -> None:
    (finding,) = _check(f"VAULT_KEY={SECRET}\nLLM_PROVIDER=stub\nvault_key={SECRET}\n")
    assert finding.kind == "duplicate"
    assert "lines 1, 3" in finding.message and "Only line 3" in finding.message


@pytest.mark.parametrize(
    ("line", "allowed"),
    [
        ("CRAWLER_MIN_DELAY_S=2", "a whole number from 5 to 60"),
        ("DB_POOL_SIZE=none", "a whole number, 1 or more"),
        ("AUTO_SUBMIT=perhaps", "true or false"),
        ("LLM_TASK_CHAT=gemini", "one of: ollama, kaggle"),
        ("RESUME_LAYOUT=wide", "one of: "),
        ("CAREER_OPS_MAP_COUNTRY=usa", "text that matches"),
        ("LLM_PROVIDER=chatty", "one of: stub, ollama"),
        ("LLM_TASK_TAILOR=chatty", "one of: auto, stub"),
    ],
)
def test_a_refused_value_says_what_is_allowed_and_not_what_was_given(line, allowed) -> None:
    (finding,) = _check(line)
    name, given = line.split("=")
    assert (finding.kind, finding.settings, finding.line) == ("refused", (name,), 1)
    assert allowed in finding.message
    assert given not in finding.message.removeprefix(name).replace(allowed, "").split()


@pytest.mark.parametrize("value", ["", "2", "5", "true", "x"])
def test_the_check_refuses_what_the_settings_refuse(value) -> None:
    for name in Settings.model_fields:
        try:
            Settings(_env_file=None, **{name: value})  # type: ignore[arg-type]
            refused = False
        except ValidationError:
            refused = True
        if name in ("llm_provider", "llm_task_tailor", "llm_task_cover_letter"):
            continue  # any text is stored, and the provider factory refuses it later
        if name == "llm_task_open_ended":
            continue
        found = [f.kind for f in _check(f"{name.upper()}={value}") if f.kind == "refused"]
        assert bool(found) is refused, name


def test_every_setting_can_be_described() -> None:
    assert all(describe(field) for field in Settings.model_fields.values())


def test_the_provider_names_are_the_ones_that_can_be_built() -> None:
    from packages.llm.provider import LLMError, _build_provider

    for name in PROVIDER_KEYS:
        try:
            _build_provider(name)
        except LLMError as exc:
            assert "unknown" not in str(exc), name
    with pytest.raises(LLMError, match="unknown"):
        _build_provider("chatty")


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("LLM_PROVIDER=gemini\nGEMINI_API_KEY=\n", ("LLM_PROVIDER", "GEMINI_API_KEY")),
        ("LLM_TASK_TAILOR=OpenRouter\n", ("LLM_TASK_TAILOR", "OPENROUTER_API_KEY")),
        ("AUTO_SUBMIT=true\n", ("AUTO_SUBMIT", "MIN_MATCH_SCORE")),
        ("AUTO_SUBMIT=yes\nMIN_MATCH_SCORE=0\n", ("AUTO_SUBMIT", "MIN_MATCH_SCORE")),
        (
            "CRAWLER_STORE_SEARCH_AREA_ONLY=1\nSEARCH_US_ONLY=false\n",
            ("CRAWLER_STORE_SEARCH_AREA_ONLY", "SEARCH_US_ONLY"),
        ),
        (
            "CHAT_SEMANTIC_CANDIDATES=true\n",
            ("CHAT_SEMANTIC_CANDIDATES", "CHAT_QWEN_SEARCH", "CHAT_QWEN_ONLY"),
        ),
        ("NOTIFY_BACKENDS=log,webhook\n", ("NOTIFY_BACKENDS", "NOTIFY_WEBHOOK_URL")),
    ],
)
def test_settings_that_conflict_are_named_together(text, names) -> None:
    (finding,) = _check(text)
    assert (finding.kind, finding.settings) == ("conflict", names)


@pytest.mark.parametrize(
    "text",
    [
        f"LLM_PROVIDER=gemini\nGEMINI_API_KEY={SECRET}\n",
        "AUTO_SUBMIT=true\nMIN_MATCH_SCORE=0.8\n",
        "CRAWLER_STORE_SEARCH_AREA_ONLY=true\n",
        "CHAT_SEMANTIC_CANDIDATES=true\nCHAT_QWEN_ONLY=true\n",
        "export LLM_PROVIDER='ollama'  # a comment\n",
        "COMPOSE_PROJECT_NAME=jobs\nGRAFANA_PORT=3002\n",
    ],
)
def test_settings_that_agree_are_not_reported(text) -> None:
    assert _check(text) == []


def test_the_shell_wins_over_the_file() -> None:
    text = "LLM_PROVIDER=gemini\n"
    assert _check(text, {"GEMINI_API_KEY": SECRET}) == []
    (finding,) = _check("CRAWLER_MIN_DELAY_S=5\n", {"CRAWLER_MIN_DELAY_S": "1"})
    assert finding.line is None and "in the shell" in finding.message


# --------------------------------------------------------------------------
# No value, ever
# --------------------------------------------------------------------------

#: Every way a key lands in the wrong place that this suite can think of.
PLANTED = [
    *(f"{name.upper()}={SECRET}" for name in Settings.model_fields),
    f"GEMINI_KEY={SECRET}",
    SECRET,
    f"{SECRET}=",
    FERNET,
    f"{TOKEN_AS_NAME}=dummy",
    f"GEMINI_API_KEY{SECRET}=",
    f"GEMINI_API_KEY {SECRET}",
    f'VAULT_KEY="{SECRET}',
    f"LLM_PROVIDER=gemini {SECRET}",
    f"VAULT_KEY={SECRET}\nVAULT_KEY={SECRET}",
    f"DATABASE_URL=postgresql://u:{SECRET}@localhost:notaport/x",
]


@pytest.mark.parametrize("text", PLANTED)
@pytest.mark.parametrize("argv", [["settings", "--check"], ["settings"]])
async def test_a_planted_secret_is_never_printed(text, argv, env_file, capsys) -> None:
    env_file(text)
    for command in (argv, [*argv, "--json"]):
        await run(command)
        out, err = capsys.readouterr()
        for secret in (SECRET, FERNET.rstrip("="), TOKEN_AS_NAME):
            assert secret not in out + err
        assert out or err


def test_a_key_pasted_where_a_name_belongs_is_given_by_line() -> None:
    (alone,) = _check(f"\n{SECRET}\n")
    assert (alone.kind, alone.line) == ("unreadable", 2)
    (finding,) = _check(FERNET)
    assert finding.text() == "line 1: no setting has this name."


# --------------------------------------------------------------------------
# The command
# --------------------------------------------------------------------------


async def test_check_exits_1_with_findings_and_0_without(env_file, capsys) -> None:
    env_file("CRAWLER_MIN_DELAY_S=1\n")
    assert await run(["settings", "--check", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["findings"][0]["kind"] == "refused"
    env_file("CRAWLER_MIN_DELAY_S=6\n")
    assert await run(["settings", "--check"]) == 0
    assert "Nothing wrong" in capsys.readouterr().out


async def test_changed_settings_are_listed_by_name_with_the_default(env_file, capsys) -> None:
    env_file(f"CRAWLER_MIN_DELAY_S=17\nGEMINI_API_KEY={SECRET}\nLEASE_SECONDS=300\nWORKER_ID=\n")
    assert await run(["settings"]) == 0
    out = capsys.readouterr().out
    assert "CRAWLER_MIN_DELAY_S" in out and "GEMINI_API_KEY" in out and "17" not in out.split()
    assert "LEASE_SECONDS" not in out and "WORKER_ID" not in out


def test_the_line_given_is_where_the_default_is(env_file) -> None:
    env_file(
        "CRAWLER_MIN_DELAY_S=17\nDATABASE_URL=postgresql://jobrunner:jobrunner@localhost:5432/jobrunner\n"
    )
    (changed,) = changed_settings(get_settings())
    path, line = changed.default_at.split(":")
    assert "crawler_min_delay_s" in (ROOT / path).read_text().splitlines()[int(line) - 1]


async def test_invalid_settings_point_to_the_check(env_file, capsys) -> None:
    env_file(f"CRAWLER_MIN_DELAY_S={SECRET}\n")
    assert await run(["setup"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "settings --check" in err and SECRET not in err


async def test_a_file_that_is_not_text_is_one_sentence(env_file, capsys) -> None:
    env_file(b"VAULT_KEY=\xff\xfe\n")
    for argv in (["settings", "--check"], ["settings"], ["setup"]):
        assert await run(argv) == 1
        assert "not UTF-8" in capsys.readouterr().err
