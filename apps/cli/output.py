"""What a command hands back, and the exit code that says how it went."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Any


class ExitCode(IntEnum):
    DONE = 0
    FAILED = 1
    WRONG_USE = 2
    NO_API = 3
    WAITING = 4


@dataclass(frozen=True)
class Result:
    """`data` is printed under `--json`, and `text` otherwise."""

    data: Any
    text: str
    code: ExitCode = ExitCode.DONE


class CommandError(Exception):
    """Ends the command: one sentence on stderr, and nothing on stdout."""

    def __init__(self, message: str, code: ExitCode = ExitCode.FAILED) -> None:
        super().__init__(message)
        self.code = code


def bullets(title: str, items: list[str]) -> list[str]:
    """A titled list, or no lines when there is nothing to list."""
    return ["", f"{title}:", *(f"  - {item}" for item in items)] if items else []
