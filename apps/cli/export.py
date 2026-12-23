"""`export` and `render`: a job as a folder, and a résumé as a file."""

from __future__ import annotations

import argparse
import binascii
import uuid
from base64 import b64decode
from pathlib import Path
from typing import Any

from apps.cli import api
from apps.cli.output import CommandError, ExitCode, Result
from packages.export.files import summary, write_files

FORMATS = ("pdf", "docx", "txt", "latex")
#: The API parses the approved résumé again, or lays one out as Word.
FILE_TIMEOUT_S = 120.0
_PRIVATE = (
    "your name, email, phone, address, links, salary and work authorization answers, "
    "this job's recruiter mail, and the résumé and cover letter files as they were approved"
)


def _read(folder: Path) -> Result:
    try:
        text = summary(folder)
    except OSError as exc:
        raise CommandError(f"Cannot read {folder}: {exc.strerror or 'not readable'}.") from exc
    except (ValueError, TypeError) as exc:
        raise CommandError(f"{folder} is not an unchanged export: {exc}.") from exc
    return Result({"folder": str(folder), "summary": text}, text.rstrip())


def _wanted(args: argparse.Namespace) -> tuple[uuid.UUID, Path]:
    if args.application is None or args.dir is None:
        raise CommandError(
            "Give an application's id and a new folder, or --read with a folder.",
            ExitCode.WRONG_USE,
        )
    if args.dir.exists() or args.dir.is_symlink():
        raise CommandError(f"{args.dir} already exists, and an export is never written over one.")
    if not args.dir.parent.is_dir():
        raise CommandError(f"There is no folder {args.dir.parent} to write into.")
    if args.include_private and not args.yes:
        raise CommandError(
            f"Nothing was written. --include-private adds {_PRIVATE}. Add --yes to write them.",
            ExitCode.WAITING,
        )
    return args.application, args.dir


def _received(found: dict[str, Any]) -> dict[str, bytes]:
    try:
        return {
            file["name"]: b64decode(file["content_base64"], validate=True)
            for file in found["files"]
        }
    except (KeyError, TypeError, binascii.Error) as exc:
        raise CommandError("The API's answer was not an export. Nothing was written.") from exc


async def export(args: argparse.Namespace) -> Result:
    if args.read is not None:
        if args.application or args.dir or args.include_private or args.yes:
            raise CommandError("--read takes a folder and nothing else.", ExitCode.WRONG_USE)
        return _read(args.read)
    application, folder = _wanted(args)
    found = await api.call(
        api.Route.EXPORT,
        application_id=application,
        params={"include_private": args.include_private},
        timeout=FILE_TIMEOUT_S,
    )
    files = _received(found)
    try:
        write_files(files, folder)
    except FileExistsError as exc:
        raise CommandError(f"{folder} already exists. Nothing was written.") from exc
    except OSError as exc:
        raise CommandError(f"Cannot write {folder}: {exc.strerror or 'failed'}.") from exc
    except ValueError as exc:
        raise CommandError(f"{exc}. Nothing was written.") from exc
    names = sorted(files)
    kept = (
        f"It holds {_PRIVATE}."
        if args.include_private
        else "Your private details were taken out. Read the files before you share them."
    )
    text = "\n".join([f"Wrote {folder}", *(f"  {name}" for name in names), kept])
    data = {"folder": str(folder), "files": names, "include_private": args.include_private}
    return Result(data, text)


def _kind(data: bytes) -> str:
    if data.startswith(b"%PDF"):
        return "pdf"
    return "docx" if data.startswith(b"PK\x03\x04") else "txt"


def _as_text(data: bytes) -> bytes:
    from packages.tailor.parse import ParseError, extract_text

    try:
        return (extract_text(data, f"resume.{_kind(data)}").rstrip() + "\n").encode()
    except ParseError as exc:
        raise CommandError(f"The résumé's text could not be read: {exc}") from exc


async def _rendered(resume: uuid.UUID, wanted: str) -> bytes:
    route = {"docx": api.Route.RESUME_DOCX, "latex": api.Route.RESUME_LATEX}.get(
        wanted, api.Route.RESUME_FILE
    )
    data = await api.download(route, resume_id=resume, timeout=FILE_TIMEOUT_S)
    if wanted == "txt":
        return _as_text(data)
    if wanted == "pdf" and _kind(data) != "pdf":
        raise CommandError(
            "This résumé was not saved as a PDF. Use --format docx or txt, or save it as a "
            "version in the dashboard's résumé studio."
        )
    return data


async def render(args: argparse.Namespace) -> Result:
    out: Path = args.out
    if out.is_dir():
        raise CommandError(f"{out} is a folder. Name a file.")
    if not args.force and (out.exists() or out.is_symlink()):
        raise CommandError(f"{out} already exists. Add --force to replace it.")
    data = await _rendered(args.resume, args.format)
    try:
        # "x" and not a second look: a file made since the first one is kept too.
        with out.open("wb" if args.force else "xb") as stream:
            stream.write(data)
    except FileExistsError as exc:
        raise CommandError(f"{out} already exists. Add --force to replace it.") from exc
    except OSError as exc:
        raise CommandError(f"Cannot write {out}: {exc.strerror or 'failed'}.") from exc
    written = {"file": str(out), "format": args.format, "bytes": len(data)}
    return Result(written, f"Wrote {out} ({len(data)} bytes). It holds your contact details.")
