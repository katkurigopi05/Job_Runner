"""Exercise the public Make target in an isolated directory."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = (
    "packages/crawler/example.py",
    "tests/test_example_reader.py",
    "tests/fixtures/example/source.md",
)


@pytest.fixture
def checkout(tmp_path):
    (tmp_path / "scripts").mkdir()
    for name in ("Makefile", "scripts/new_reader.py"):
        shutil.copyfile(ROOT / name, tmp_path / name)
    return tmp_path


def _run(checkout, name):
    return subprocess.run(
        ["make", "new-reader", f"name={name}", f"PY={Path(sys.executable).parent}"],
        cwd=checkout,
        capture_output=True,
        text=True,
        check=False,
    )


def _files(checkout):
    return {
        p.relative_to(checkout).as_posix(): p.read_bytes()
        for p in checkout.rglob("*")
        if p.is_file()
    }


def test_make_new_reader_writes_only_the_three_scaffold_files(checkout):
    before = _files(checkout)
    result = _run(checkout, "example")

    assert result.returncode == 0, result.stderr
    after = _files(checkout)
    assert after.keys() - before.keys() == set(OUTPUTS)
    assert all(after[path] == value for path, value in before.items())
    assert b"PostingExtractor" in after[OUTPUTS[0]]
    assert b"test_reader_contract" in after[OUTPUTS[1]]
    assert b"robots.txt" in after[OUTPUTS[2]]
    assert "packages/crawler/extract.py" in result.stdout
    assert "packages/crawler/find_boards.py" in result.stdout

    for path in OUTPUTS[:2]:
        compile(after[path], path, "exec")


@pytest.mark.parametrize("name", ["", "../elsewhere", "class", "bad-name"])
def test_invalid_name_creates_nothing(checkout, name):
    before = _files(checkout)
    result = _run(checkout, name)

    assert result.returncode != 0
    assert "name must be" in result.stderr
    assert _files(checkout) == before


@pytest.mark.parametrize("existing", OUTPUTS)
def test_any_existing_file_prevents_all_writes(checkout, existing):
    path = checkout / existing
    path.parent.mkdir(parents=True)
    path.write_text("keep me")
    before = _files(checkout)
    result = _run(checkout, "example")

    assert result.returncode != 0
    assert f"Refusing to overwrite {existing}" in result.stderr
    assert _files(checkout) == before
