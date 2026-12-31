"""Storage, vault, and the LLM stub — the Phase 0 modules.

None of these need a database.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import BaseModel

from packages.core.storage import LocalStorage, receipt_key, resume_key
from packages.core.vault import Vault, VaultError, VaultKeyMissingError, generate_key
from packages.llm.provider import LLMError, StubProvider, build_provider

# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------


def test_put_and_get(tmp_path) -> None:
    storage = LocalStorage(tmp_path)
    storage.put("receipts/app-1/shot.png", b"binary")
    assert storage.get("receipts/app-1/shot.png") == b"binary"
    assert storage.exists("receipts/app-1/shot.png")


def test_put_new_retries_an_occupied_suffix(tmp_path, monkeypatch) -> None:
    storage = LocalStorage(tmp_path)
    storage.put("resume.pdf", b"original")
    storage.put("resume-aaaaaaaa.pdf", b"first collision")
    storage.put("resume-bbbbbbbb.pdf", b"second collision")
    suffixes = (UUID(hex=prefix + "0" * 24) for prefix in ("aaaaaaaa", "bbbbbbbb", "cccccccc"))
    monkeypatch.setattr("packages.core.storage.uuid4", lambda: next(suffixes))

    saved = storage.put_new("resume.pdf", b"new")

    assert storage.get("resume.pdf") == b"original"
    assert storage.get("resume-aaaaaaaa.pdf") == b"first collision"
    assert storage.get("resume-bbbbbbbb.pdf") == b"second collision"
    assert saved == "resume-cccccccc.pdf"
    assert storage.get(saved) == b"new"


def test_put_file_and_delete(tmp_path) -> None:
    source = tmp_path / "src.pdf"
    source.write_bytes(b"%PDF")
    storage = LocalStorage(tmp_path / "root")

    storage.put_file("resumes/c1/v1/resume.pdf", source)
    assert storage.get("resumes/c1/v1/resume.pdf") == b"%PDF"

    storage.delete("resumes/c1/v1/resume.pdf")
    assert not storage.exists("resumes/c1/v1/resume.pdf")


def test_nested_keys_create_directories(tmp_path) -> None:
    storage = LocalStorage(tmp_path)
    storage.put("a/b/c/d.txt", b"x")
    assert storage.path_for("a/b/c/d.txt").is_file()


@pytest.mark.parametrize(
    "key",
    ["../escape.txt", "a/../../escape.txt", "/absolute.txt", ""],
)
def test_keys_cannot_escape_the_root(tmp_path, key: str) -> None:
    """Keys carry user-influenced text, so traversal must be impossible."""
    storage = LocalStorage(tmp_path / "root")
    with pytest.raises(ValueError):
        storage.put(key, b"x")


def test_key_helpers() -> None:
    assert receipt_key("app-1", "filled.png") == "receipts/app-1/filled.png"
    assert resume_key("c-1", 2, "cv.pdf") == "resumes/c-1/v2/cv.pdf"


def test_delete_is_idempotent(tmp_path) -> None:
    LocalStorage(tmp_path).delete("never/existed.txt")


# --------------------------------------------------------------------------
# Vault
# --------------------------------------------------------------------------


def test_roundtrip(tmp_path) -> None:
    vault = Vault(key=generate_key(), root=tmp_path)
    vault.put("cand-1", {"workday_password": "hunter2"})
    assert vault.get("cand-1") == {"workday_password": "hunter2"}


def test_ciphertext_does_not_contain_the_secret(tmp_path) -> None:
    """The whole point: plaintext never lands on disk."""
    vault = Vault(key=generate_key(), root=tmp_path)
    vault.put("cand-1", {"password": "super-secret-value"})

    on_disk = (tmp_path / "cand-1.enc").read_bytes()
    assert b"super-secret-value" not in on_disk
    assert b"password" not in on_disk


def test_wrong_key_cannot_decrypt(tmp_path) -> None:
    Vault(key=generate_key(), root=tmp_path).put("cand-1", {"a": "b"})

    with pytest.raises(VaultError, match="wrong VAULT_KEY"):
        Vault(key=generate_key(), root=tmp_path).get("cand-1")


def test_missing_key_refuses_rather_than_storing_plaintext(tmp_path, monkeypatch) -> None:
    from packages.core.config import get_settings

    # Clearing the variable is not enough: Settings also reads the selected
    # env file. Run from a directory with none, which exercises the default
    # selection path without mutating Pydantic's process-wide model config.
    monkeypatch.delenv("VAULT_KEY", raising=False)
    monkeypatch.delenv("JOBRUNNER_ENV_FILE", raising=False)
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    try:
        with pytest.raises(VaultKeyMissingError):
            Vault(root=tmp_path)
    finally:
        get_settings.cache_clear()


def test_invalid_key_is_rejected(tmp_path) -> None:
    with pytest.raises(VaultError, match="not a valid Fernet key"):
        Vault(key="not-a-real-key", root=tmp_path)


def test_unknown_ref_raises(tmp_path) -> None:
    with pytest.raises(VaultError, match="no secrets stored"):
        Vault(key=generate_key(), root=tmp_path).get("nope")


@pytest.mark.parametrize("ref", ["../escape", "a/b", ".."])
def test_refs_cannot_traverse(tmp_path, ref: str) -> None:
    vault = Vault(key=generate_key(), root=tmp_path)
    with pytest.raises(ValueError):
        vault.put(ref, {"a": "b"})


def test_repr_does_not_leak(tmp_path) -> None:
    vault = Vault(key=generate_key(), root=tmp_path)
    assert "redacted" in repr(vault)


# --------------------------------------------------------------------------
# LLM stub
# --------------------------------------------------------------------------


class _Answer(BaseModel):
    text: str


async def test_stub_returns_canned_response() -> None:
    provider = StubProvider({"tailor": "rewritten bullet"})
    assert await provider.complete("sys", "please tailor this") == "rewritten bullet"


async def test_stub_marks_unknown_prompts_obviously() -> None:
    """An unrecognized prompt must not return plausible-looking prose."""
    provider = StubProvider()
    assert await provider.complete("sys", "anything") == StubProvider.UNKNOWN


async def test_stub_records_calls_for_audit() -> None:
    provider = StubProvider()
    await provider.complete("sys", "first")
    await provider.complete("sys", "second")

    assert len(provider.calls) == 2
    assert provider.last_prompt() == ("sys", "second")


async def test_stub_json_mode() -> None:
    provider = StubProvider({"classify": '{"text": "interview"}'})
    result = await provider.complete_json("sys", "classify this", _Answer)
    assert result.text == "interview"


async def test_stub_json_fails_loudly_without_a_canned_answer() -> None:
    with pytest.raises(LLMError):
        await StubProvider().complete_json("sys", "unknown", _Answer)


def test_build_provider_defaults_to_stub(monkeypatch, tmp_path) -> None:
    """The shipped default, independent of whatever this machine is configured for.

    This asserted a default while reading the developer's own `.env`, so the
    moment the owner set `LLM_PROVIDER=gemini` — the documented way to enable
    real tailoring — the suite went red on an unrelated file. A test whose
    result depends on local configuration is not testing the default.
    """
    from packages.core.config import get_settings

    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("JOBRUNNER_ENV_FILE", raising=False)
    # Settings reads `.env` relative to the working directory, so moving out of
    # the repo is what makes "no configuration at all" reachable.
    monkeypatch.chdir(tmp_path)

    get_settings.cache_clear()
    try:
        assert build_provider().name == "stub"
    finally:
        get_settings.cache_clear()


def test_unimplemented_provider_raises() -> None:
    with pytest.raises(LLMError, match="unknown or not implemented"):
        build_provider("invalid_provider")


def test_vault_root_is_outside_storage(monkeypatch, tmp_path) -> None:
    """Encrypted credentials must not live in the tree you copy off the box.

    storage/ holds résumés, screenshots, and browser profiles. If the vault
    sat inside it, backing up or inspecting that tree would carry the
    ciphertext along with the PII.
    """
    from pathlib import Path

    from packages.core.config import get_settings

    get_settings.cache_clear()
    try:
        settings = get_settings()
        storage_root = Path(settings.storage_root).resolve()
        vault_root = Path(settings.vault_root).resolve()
        assert storage_root != vault_root
        assert storage_root not in vault_root.parents
    finally:
        get_settings.cache_clear()


# --------------------------------------------------------------------------
# Storage size cap
# --------------------------------------------------------------------------


def test_oversized_put_is_rejected(tmp_path) -> None:
    from packages.core.storage import StorageLimitError

    storage = LocalStorage(tmp_path, max_file_mb=1)
    with pytest.raises(StorageLimitError, match="over the"):
        storage.put("big.png", b"x" * (2 * 1024 * 1024))


def test_oversized_put_file_is_rejected(tmp_path) -> None:
    from packages.core.storage import StorageLimitError

    source = tmp_path / "big.pdf"
    source.write_bytes(b"x" * (2 * 1024 * 1024))
    storage = LocalStorage(tmp_path / "root", max_file_mb=1)

    with pytest.raises(StorageLimitError):
        storage.put_file("big.pdf", source)


def test_within_limit_is_accepted(tmp_path) -> None:
    storage = LocalStorage(tmp_path, max_file_mb=1)
    storage.put("small.png", b"x" * 1024)
    assert storage.exists("small.png")


def test_enforce_limit_deletes_an_oversized_file(tmp_path) -> None:
    """Screenshots go straight to a path; size is only knowable afterwards."""
    storage = LocalStorage(tmp_path, max_file_mb=1)
    target = storage.path_for("shot.png")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"x" * (2 * 1024 * 1024))

    assert storage.enforce_limit("shot.png") is False
    assert not storage.exists("shot.png")


def test_enforce_limit_keeps_a_small_file(tmp_path) -> None:
    storage = LocalStorage(tmp_path, max_file_mb=1)
    storage.put("shot.png", b"x" * 1024)
    assert storage.enforce_limit("shot.png") is True
    assert storage.exists("shot.png")


@pytest.mark.parametrize("key", [".", "nested/..", "../root-sibling/outside.txt"])
def test_storage_rejects_root_and_sibling_prefix(tmp_path, key):
    storage = LocalStorage(tmp_path / "root")
    with pytest.raises(ValueError):
        storage.path_for(key)


def test_storage_rejects_symlink_escape_for_every_operation(tmp_path):
    root = tmp_path / "root"
    storage = LocalStorage(root)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.txt").write_text("synthetic private data")
    (root / "linked").symlink_to(outside, target_is_directory=True)
    source = tmp_path / "input.txt"
    source.write_text("synthetic input")
    operations = [
        lambda: storage.put("linked/private.txt", b"replacement"),
        lambda: storage.put_file("linked/private.txt", source),
        lambda: storage.get("linked/private.txt"),
        lambda: storage.exists("linked/private.txt"),
        lambda: storage.delete("linked/private.txt"),
        lambda: storage.path_for("linked/private.txt"),
    ]
    for operation in operations:
        with pytest.raises(ValueError):
            operation()
    assert (outside / "private.txt").read_text() == "synthetic private data"


def test_storage_preserves_unicode_and_internal_relative_keys(tmp_path):
    storage = LocalStorage(tmp_path)
    storage.put("drafts/../résumés/Alex Rivera.txt", b"synthetic resume")
    assert storage.get("résumés/Alex Rivera.txt") == b"synthetic resume"
