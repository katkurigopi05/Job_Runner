"""`jobrunner export` and `jobrunner render`: what they write, and what they refuse."""

import json
import uuid
from base64 import b64encode
from pathlib import Path

import httpx
import pytest

from apps.cli import api
from apps.cli.main import run
from apps.mcp.client import JobrunnerClient
from packages.export.files import UnfinishedWrite
from packages.export.job_folder import ApprovedResume, JobFolder, PrivateDetails, render
from packages.tailor.docx_export import render_docx
from packages.tailor.parse import parse_text

ID = str(uuid.uuid4())
PDF = b"%PDF-1.7 made up"
FILES = render(
    JobFolder(
        title="Engineer",
        url="https://jobs.example.test/1",
        posting_text="Python.",
        read_at=None,
        status="running",
        next_action="Wait",
        approved_resume=ApprovedResume(text="Avery Fiction builds."),
        private=PrivateDetails(name="Avery Fiction"),
    )
)


def _export(files: dict[str, bytes]) -> bytes:
    listed = [{"name": n, "content_base64": b64encode(d).decode()} for n, d in files.items()]
    return json.dumps({"files": listed}).encode()


@pytest.fixture
def served(monkeypatch):
    """Answer each path with bytes, and keep the requests."""

    def install(**answers: bytes) -> list[httpx.Request]:
        asked: list[httpx.Request] = []

        def answer(request: httpx.Request) -> httpx.Response:
            asked.append(request)
            found = answers.get(request.url.path.rsplit("/", 1)[-1])
            if found is None:
                error = {"code": "not_found", "message": "no such thing"}
                return httpx.Response(404, json={"error": error})
            return httpx.Response(200, content=found)

        transport = httpx.MockTransport(answer)
        monkeypatch.setattr(
            api, "open_client", lambda timeout: JobrunnerClient("http://test", transport=transport)
        )
        return asked

    return install


async def test_export_writes_a_folder_that_reads_back_offline(served, tmp_path, capsys) -> None:
    asked = served(export=_export(FILES))
    folder = tmp_path / "acme"
    assert await run(["export", ID, str(folder), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["files"] == sorted(FILES)
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == FILES
    assert folder.stat().st_mode & 0o077 == 0
    assert asked[0].url.params["include_private"] == "false"

    assert await run(["export", "--read", str(folder)]) == 0
    assert "Status: running" in capsys.readouterr().out and len(asked) == 1
    (folder / "job.md").write_text("changed")
    assert await run(["export", "--read", str(folder)]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "SHA-256" in err


async def test_export_never_writes_over_a_folder(served, tmp_path, capsys) -> None:
    asked = served(export=_export(FILES))
    (tmp_path / "acme").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "nowhere")
    for name in ("acme", "link"):
        assert await run(["export", ID, str(tmp_path / name)]) == 1
        assert "already exists" in capsys.readouterr().err
    assert await run(["export", ID, str(tmp_path / "no" / "acme")]) == 1
    assert asked == [] and list((tmp_path / "acme").iterdir()) == []


async def test_private_details_need_a_second_yes(served, tmp_path, capsys) -> None:
    asked = served(export=_export(FILES))
    argv = ["export", ID, str(tmp_path / "acme"), "--include-private"]
    assert await run(argv) == 4
    out, err = capsys.readouterr()
    assert out == "" and "salary" in err and "--yes" in err
    assert asked == [] and not (tmp_path / "acme").exists()
    assert await run([*argv, "--yes"]) == 0
    assert asked[0].url.params["include_private"] == "true"


@pytest.mark.parametrize(
    "answer",
    [
        _export({**FILES, "../escaped": b"x"}),
        _export({"README.md": b"x"}),
        b'{"files": [{"name": "README.md", "content_base64": "not base64!"}]}',
        b'{"detail": "something else"}',
    ],
)
async def test_an_answer_that_is_not_an_export_writes_nothing(
    answer, served, tmp_path, capsys
) -> None:
    served(export=answer)
    assert await run(["export", ID, str(tmp_path / "acme")]) == 1
    assert "Nothing was written" in capsys.readouterr().err
    assert not (tmp_path / "acme").exists() and not (tmp_path / "escaped").exists()


@pytest.mark.parametrize(
    "argv", [["export"], ["export", ID], ["export", "x", "d"], ["export", ID, "d", "--read", "e"]]
)
async def test_export_wrong_use_is_2(argv, served, capsys) -> None:
    asked = served()
    assert await run(argv) == 2 and asked == []
    assert capsys.readouterr().out == ""


async def test_reading_a_folder_that_is_not_one_is_1(tmp_path, capsys) -> None:
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "sources.json").write_bytes(b"\xff")
    for name in ("missing", "bad"):
        assert await run(["export", "--read", str(tmp_path / name)]) == 1
        assert capsys.readouterr().err.startswith("jobrunner: ")


WORD = render_docx(parse_text("Avery Fiction\n\nSkills\nPython\n"))


@pytest.mark.parametrize(
    ("wanted", "path", "stored", "expected"),
    [
        ("pdf", "file", PDF, PDF),
        ("docx", "docx", WORD, WORD),
        ("latex", "latex", b"\\documentclass{article}", b"\\documentclass{article}"),
        ("txt", "file", b"Avery Fiction\n", b"Avery Fiction\n"),
        # An older encoding is still a résumé.
        ("txt", "file", b"Ren\xe9 Fiction\n", "Ren\ufffd Fiction\n".encode()),
    ],
)
async def test_render_saves_each_format(
    wanted, path, stored, expected, served, tmp_path, capsys
) -> None:
    asked = served(**{path: stored})
    out = tmp_path / "resume"
    assert await run(["render", ID, "--format", wanted, "--out", str(out)]) == 0
    assert out.read_bytes() == expected
    assert [r.url.path for r in asked] == [f"/resumes/{ID}/{path}"]


PAGE = b"\n<!DOCTYPE html><html><body>Another program</body></html>"


@pytest.mark.parametrize(
    ("wanted", "path"), [("pdf", "file"), ("txt", "file"), ("docx", "docx"), ("latex", "latex")]
)
@pytest.mark.parametrize(
    "answer",
    [PAGE, b'{"status": "ok"}', b"", b"PK\x03\x04 not a Word file", b"\x89PNG\r\n\x1a\n\xff"],
    ids=["web page", "json", "empty", "broken zip", "picture"],
)
async def test_an_answer_that_is_no_resume_is_not_saved(
    answer, wanted, path, served, tmp_path, capsys
) -> None:
    served(**{path: answer})
    out = tmp_path / "resume"
    out.write_bytes(b"mine")
    assert await run(["render", ID, "--format", wanted, "--out", str(out), "--force"]) == 1
    said = capsys.readouterr()
    assert said.out == "" and f"not a résumé as {wanted}" in said.err
    assert "Another program" in said.err and out.read_bytes() == b"mine"


async def test_another_format_than_the_one_asked_for_is_not_saved(served, tmp_path) -> None:
    served(docx=PDF, latex=b"Avery Fiction")
    for wanted in ("docx", "latex"):
        out = tmp_path / wanted
        assert await run(["render", ID, "--format", wanted, "--out", str(out)]) == 1
        assert not out.exists()


async def test_a_text_resume_cannot_be_a_pdf(served, tmp_path, capsys) -> None:
    served(file=b"Avery Fiction\n")
    out = tmp_path / "resume.pdf"
    assert await run(["render", ID, "--format", "pdf", "--out", str(out)]) == 1
    err = capsys.readouterr().err
    assert "stored as plain text" in err and "cannot be turned into a PDF" in err
    assert not out.exists()


async def test_the_text_of_a_word_file_is_read(served, tmp_path) -> None:
    served(file=WORD)
    out = tmp_path / "resume.txt"
    assert await run(["render", ID, "--format", "txt", "--out", str(out)]) == 0
    assert "Python" in out.read_text()


async def test_render_replaces_a_file_only_with_force(served, tmp_path, capsys) -> None:
    asked = served(file=PDF)
    out = tmp_path / "resume.pdf"
    out.write_bytes(b"mine")
    argv = ["render", ID, "--format", "pdf", "--out", str(out)]
    assert await run(argv) == 1
    assert "--force" in capsys.readouterr().err
    assert out.read_bytes() == b"mine" and asked == []
    assert await run([*argv, "--force"]) == 0
    assert out.read_bytes() == PDF


async def test_a_failed_render_leaves_the_old_file(served, tmp_path, capsys) -> None:
    served(file=WORD)
    out: Path = tmp_path / "resume.pdf"
    out.write_bytes(b"mine")
    assert await run(["render", ID, "--format", "pdf", "--out", str(out), "--force"]) == 1
    err = capsys.readouterr().err
    assert "stored as a Word file" in err and "cannot be turned into a PDF" in err
    assert await run(["render", ID, "--format", "latex", "--out", str(out), "--force"]) == 1
    assert out.read_bytes() == b"mine"


async def test_nothing_is_asked_for_or_written_through_a_link(served, tmp_path, capsys) -> None:
    asked = served(export=_export(FILES), file=PDF)
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "alias").symlink_to(real)
    (real / "mine.pdf").write_bytes(b"mine")
    (tmp_path / "resume.pdf").symlink_to(real / "mine.pdf")
    render_to = ["render", ID, "--format", "pdf", "--force", "--out"]
    for argv in (
        ["export", ID, str(tmp_path / "alias" / "acme")],
        [*render_to, str(tmp_path / "alias" / "new.pdf")],
        [*render_to, str(tmp_path / "resume.pdf")],
    ):
        assert await run(argv) == 1
        assert "is a link" in capsys.readouterr().err
    assert asked == [] and [path.name for path in real.iterdir()] == ["mine.pdf"]
    assert (real / "mine.pdf").read_bytes() == b"mine"


async def test_what_a_failed_write_left_is_named(served, tmp_path, capsys, monkeypatch) -> None:
    served(export=_export(FILES), file=PDF)
    left = tmp_path / ".left"

    def fail(*args: object, **kwargs: object) -> None:
        raise UnfinishedWrite(28, "No space left on device", left)

    monkeypatch.setattr("apps.cli.export.write_files", fail)
    monkeypatch.setattr("apps.cli.export.write_file", fail)
    for argv in (
        ["export", ID, str(tmp_path / "acme")],
        ["render", ID, "--format", "pdf", "--out", str(tmp_path / "resume.pdf")],
    ):
        assert await run(argv) == 1
        err = capsys.readouterr().err
        assert "No space left" in err and str(left) in err
