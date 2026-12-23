"""What is on the disk after a write that worked, failed, or was sent through a link."""

import errno
import tempfile
from pathlib import Path

import pytest

from packages.export import files
from packages.export.files import UnfinishedWrite, linked_parent, write_file, write_files

FILES = {name: b"x" for name in (*files.REQUIRED, files.MANIFEST)}


@pytest.fixture
def here(tmp_path: Path) -> Path:
    """An empty folder: the shared fixtures keep their own in `tmp_path`."""
    folder = tmp_path / "here"
    folder.mkdir()
    return folder


def _fail_on_write(monkeypatch, number: int, code: int) -> None:
    """Fail the given write as a full disk or a refused one would."""
    real, calls = files._write_new, []

    def write(path: Path, data: bytes) -> None:
        calls.append(path)
        if len(calls) == number:
            path.write_bytes(data[:1])
            raise OSError(code, "made up")
        real(path, data)

    monkeypatch.setattr(files, "_write_new", write)


def _refuse_cleanup(monkeypatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise PermissionError(errno.EACCES, "cleanup refused")

    monkeypatch.setattr(files.os, "unlink", refuse)
    monkeypatch.setattr(files.os, "rmdir", refuse)
    monkeypatch.setattr(Path, "unlink", refuse)


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EACCES])
def test_a_failed_export_leaves_nothing(monkeypatch, here: Path, code: int) -> None:
    _fail_on_write(monkeypatch, 2, code)
    with pytest.raises(OSError) as raised:
        write_files(FILES, here / "acme")
    assert raised.value.errno == code
    assert list(here.iterdir()) == []


def test_the_folder_appears_only_when_it_is_whole(monkeypatch, here: Path) -> None:
    real, seen = files._write_new, []

    def write(path: Path, data: bytes) -> None:
        seen.append((here / "acme").exists() or path.parent.stat().st_mode & 0o077)
        real(path, data)

    monkeypatch.setattr(files, "_write_new", write)
    write_files(FILES, here / "acme")
    assert seen == [0] * len(FILES)
    assert [path.name for path in here.iterdir()] == ["acme"]


def test_the_first_error_is_kept_when_cleaning_up_fails(monkeypatch, here: Path) -> None:
    with monkeypatch.context() as patched:
        _fail_on_write(patched, 2, errno.ENOSPC)
        _refuse_cleanup(patched)
        with pytest.raises(UnfinishedWrite) as raised:
            write_files(FILES, here / "acme")
    assert raised.value.errno == errno.ENOSPC
    assert [raised.value.left] == list(here.iterdir())


def test_a_parent_that_is_a_link_is_found_at_any_level(here: Path) -> None:
    (here / "real" / "deep").mkdir(parents=True)
    alias = here / "alias"
    alias.symlink_to(here / "real")
    assert linked_parent(alias / "acme") == linked_parent(alias / "deep" / "acme") == alias
    assert linked_parent(here / "real" / "deep" / "acme") is None
    with pytest.raises(ValueError, match="link"):
        write_files(FILES, alias / "deep" / "acme")
    with pytest.raises(ValueError, match="link"):
        write_file(b"x", alias / "resume.pdf", replace=True)
    assert [path.name for path in (here / "real").iterdir()] == ["deep"]


def test_only_the_levels_the_owner_named_count(monkeypatch, here: Path) -> None:
    (here / "real" / "deep").mkdir(parents=True)
    (here / "alias").symlink_to(here / "real")
    monkeypatch.chdir(here / "alias")
    assert linked_parent(Path("deep/acme")) is None
    monkeypatch.chdir(here)
    assert linked_parent(Path("alias/acme")) == Path("alias")


def test_the_systems_own_temporary_folder_is_not_refused() -> None:
    """On macOS `/tmp` is itself a link."""
    with tempfile.TemporaryDirectory(dir="/tmp") as made:
        inside = Path(made)
        write_files(FILES, inside / "acme")
        assert (inside / "acme" / "README.md").read_bytes() == b"x"
        (inside / "alias").symlink_to(inside / "acme")
        assert linked_parent(inside / "alias" / "x") is not None


@pytest.mark.parametrize("replace", [True, False])
def test_a_failed_file_leaves_what_was_there(monkeypatch, here: Path, replace: bool) -> None:
    out = here / "resume.pdf"
    if replace:
        out.write_bytes(b"mine")
    _fail_on_write(monkeypatch, 1, errno.ENOSPC)
    with pytest.raises(OSError):
        write_file(b"new", out, replace=replace)
    assert [(path.name, path.read_bytes()) for path in here.iterdir()] == (
        [("resume.pdf", b"mine")] if replace else []
    )


def test_a_file_is_replaced_and_keeps_its_permissions(here: Path) -> None:
    out = here / "resume.pdf"
    out.write_bytes(b"mine")
    out.chmod(0o600)
    with pytest.raises(FileExistsError):
        write_file(b"new", out, replace=False)
    assert out.read_bytes() == b"mine"
    write_file(b"new", out, replace=True)
    assert out.read_bytes() == b"new" and out.stat().st_mode & 0o777 == 0o600
    assert list(here.iterdir()) == [out]


def test_a_file_is_never_written_through_a_link(here: Path) -> None:
    (here / "other").write_bytes(b"mine")
    out = here / "resume.pdf"
    out.symlink_to(here / "other")
    with pytest.raises(ValueError, match="link"):
        write_file(b"new", out, replace=True)
    assert out.is_symlink() and (here / "other").read_bytes() == b"mine"


def test_a_new_file_that_cannot_be_put_in_place_leaves_nothing(monkeypatch, here: Path) -> None:
    def refuse(*args: object) -> None:
        raise PermissionError(errno.EACCES, "made up")

    monkeypatch.setattr(Path, "replace", refuse)
    with pytest.raises(PermissionError):
        write_file(b"new", here / "resume.pdf", replace=False)
    assert list(here.iterdir()) == []
