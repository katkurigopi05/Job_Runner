"""This machine's CPU load and memory, with no new dependency (wave 6 contract A).

Load average and physical memory come from `os`. Memory in use needs one more
reading: `/proc/meminfo` on Linux, and on macOS `vm_stat`, the system's own
tool, since neither `os` nor `resource` reports free pages there. A reading
that cannot be taken is None, never a guess.
"""

from __future__ import annotations

import os
import resource
import subprocess
import sys

import structlog

from packages.llm.kaggle_metrics_kernel import memory_mib as meminfo_mib

log = structlog.get_logger(__name__)

BYTES_PER_MIB = 1024 * 1024
KIB_PER_MIB = 1024
VM_STAT = "/usr/bin/vm_stat"
VM_STAT_TIMEOUT_S = 1
#: Pages macOS can hand out without paging anything out.
_AVAILABLE_PAGES = ("Pages free", "Pages inactive", "Pages speculative")
_PAGE_SIZE_MARK = "page size of "


def load_average() -> tuple[float, float, float] | None:
    """The 1, 5 and 15 minute load averages, or None where the OS has none."""
    try:
        return os.getloadavg()
    except OSError:
        return None


def _physical_bytes() -> int | None:
    try:
        pages, size = os.sysconf("SC_PHYS_PAGES"), os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError):
        return None
    return pages * size if pages > 0 and size > 0 else None


def _read_meminfo() -> str:
    with open("/proc/meminfo", encoding="ascii") as stream:
        return stream.read(65536)


def vm_stat_available_bytes(text: str) -> int | None:
    """Free, inactive and speculative pages in bytes, from `vm_stat` output."""
    lines = text.splitlines()
    if not lines or _PAGE_SIZE_MARK not in lines[0]:
        return None
    size = lines[0].split(_PAGE_SIZE_MARK, 1)[1].split(" ", 1)[0]
    if not (size.isascii() and size.isdecimal()):
        return None
    pages: dict[str, int] = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        value = value.strip().rstrip(".")
        if name in _AVAILABLE_PAGES and value.isascii() and value.isdecimal():
            pages[name] = int(value)
    if set(pages) != set(_AVAILABLE_PAGES):
        return None
    return sum(pages.values()) * int(size)


def _mac_available_bytes() -> int | None:
    try:
        result = subprocess.run(
            [VM_STAT], capture_output=True, text=True, timeout=VM_STAT_TIMEOUT_S, check=True
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("system_metrics_vm_stat_failed", error=type(exc).__name__)
        return None
    return vm_stat_available_bytes(result.stdout)


def memory_mib() -> tuple[int | None, int | None]:
    """(used, total) MiB of this machine's memory; None where unreadable."""
    if sys.platform.startswith("linux"):
        try:
            return meminfo_mib(_read_meminfo())
        except (OSError, UnicodeDecodeError):
            return None, None
    total = _physical_bytes()
    if total is None:
        return None, None
    available = _mac_available_bytes() if sys.platform == "darwin" else None
    used = None if available is None or available > total else (total - available) // BYTES_PER_MIB
    return used, total // BYTES_PER_MIB


def peak_rss_mib() -> int | None:
    """This process's peak resident memory. macOS reports bytes, Linux KiB."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if peak <= 0:
        return None
    return peak // BYTES_PER_MIB if sys.platform == "darwin" else peak // KIB_PER_MIB
