"""Fetch, check, start and stop Qwen4 35B-A3B on the Kaggle kernel; release 27B.

Sent to the kernel as text by `packages/llm/kaggle_qwen4.py` and run there in a
namespace of its own. Standard library only, and everything it does to the
machine goes through `Machine`, so the tests run it here against a fake.

What it repeats is the owner's own test of 2026-12-07: both files of the
UD-IQ4_XS quant and the official llama.cpp b13024 CUDA 12.8 build, staged and
checked before the current model is unloaded; then llama-server on loopback
with an even layer split over the two T4s, thinking off, and the per-layer
n-gram table ("engram") kept in RAM through mmap and lazy loading. It answered
42 and 36 to the two questions in `CHECKS`. That test had one request slot; the
server now has `PARALLEL_SLOTS`, sharing one cache (owner's request, 2026-12-13).

What it prints is fixed text and numbers: never a path from the session link.
Every failure it raises is one of the sentences in `KNOWN_FAILURES`, which
setup may show to the owner as they are.
"""

from __future__ import annotations

import gc
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import urllib.request
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, NamedTuple

MODEL = "unsloth/Qwen4-35B-A3B-GGUF:UD-IQ4_XS"
HF_REVISION = "252c8a4e6592fd0e6e9a603f0230eb55eddcbe5c"
LLAMA_RELEASE = "b13024"
LLAMA_DIR = f"llama-{LLAMA_RELEASE}"
LLAMA_BUILD = f"{LLAMA_DIR}-bin-ubuntu-cuda-12.8-x64"
#: The CUDA libraries that build links to, from the same release. Kaggle's image
#: moved to CUDA 13 and dropped them; without them the server says nothing and
#: runs on the processor (2026-12-23).
CUDA_DIR = f"cudart-{LLAMA_BUILD}"
CUDA_LIBRARIES = ("libcudart.so.12", "libcublas.so.12", "libcublasLt.so.12")
ROOT = Path("/kaggle/tmp/jobrunner-qwen4")
INPUT_ROOT = Path("/kaggle/input")
#: Bound the walk under /kaggle/input so a huge attached dataset cannot stall setup.
INPUT_MAX_DEPTH = 6
INPUT_MAX_DIRS = 500
PORT = 18184
ALIAS = "qwen4-35b-a3b-ud-iq4-xs"
GPU_COUNT = 2
#: A GPU at or under this holds no model. A CUDA context alone measured 125 MiB.
RELEASED_MIB = 1536
#: Room beyond the files themselves, for the unpacked server and its log.
SCRATCH_MARGIN_BYTES = 2 * 10**9
STOP_TIMEOUT_S = 90.0
RELEASE_TIMEOUT_S = 60.0
START_TIMEOUT_S = 900.0
#: The first answer after a start reads the weights in; the owner's took 125 s.
FIRST_ANSWER_TIMEOUT_S = 600.0
ANSWER_TIMEOUT_S = 120.0
CHECKS = (
    ("What is 19 plus 23? Reply with just the number.", "42"),
    ("Compute 17 plus 19. Give only the number.", "36"),
)

NEEDS_TWO_GPUS = "Qwen4 needs two T4 GPUs. Choose GPU T4 x2 in the notebook's settings."
NO_SCRATCH = "There is not enough free space in /kaggle/tmp for Qwen4's 32 GB of files."
DOWNLOAD_FAILED = (
    "Could not download Qwen4's files. Turn on Internet in the notebook's settings and retry."
)
CHECKSUM_DIFFERS = "A downloaded Qwen4 file does not match its pinned SHA-256, so it was deleted."
NOT_FETCHED = "Qwen4's files have not been downloaded and checked in this session."
SERVER_MISSING = "The checked llama.cpp archive holds no llama-server."
MODEL_BUSY = "The loaded Kaggle model is still answering a request. Try again when it finishes."
MEMORY_NOT_RELEASED = (
    "GPU memory was not released after stopping the other model. "
    "Restart the Kaggle kernel and retry."
)
STILL_LOADED_27B = "Qwen 27B is still loaded in this kernel, so Qwen4 was not started."
SERVER_EXITED = "llama-server stopped while loading Qwen4. Check the GPUs and retry."
SERVER_SLOW = "Qwen4 did not finish loading within 15 minutes."
NOT_ON_GPUS = (
    "Qwen4 loaded on the processor instead of the GPUs, so it was stopped. "
    "Restart the Kaggle kernel and retry."
)
WRONG_ANSWER = "Qwen4 answered the check questions wrongly, so it was not made available."
KNOWN_FAILURES = (
    NEEDS_TWO_GPUS,
    NO_SCRATCH,
    DOWNLOAD_FAILED,
    CHECKSUM_DIFFERS,
    NOT_FETCHED,
    SERVER_MISSING,
    MODEL_BUSY,
    MEMORY_NOT_RELEASED,
    STILL_LOADED_27B,
    SERVER_EXITED,
    SERVER_SLOW,
    NOT_ON_GPUS,
    WRONG_ANSWER,
)


class Artifact(NamedTuple):
    name: str
    url: str
    size: int
    sha256: str


_HF = f"https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/{HF_REVISION}/UD-IQ4_XS/"
MODEL_FILE = Artifact(
    "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
    _HF + "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
    20_516_282_464,
    "9ac1d6d207656af457571f7acd06896f0af1a71c40cd14ea1c99d2c1d2bd1832",
)
#: The per-layer n-gram table only (the repo's engram/README.md).
ENGRAM_FILE = Artifact(
    "Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf",
    _HF + "Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf",
    11_520_258_240,
    "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4",
)
_LLAMA = f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_RELEASE}/"
LLAMA_ARCHIVE = Artifact(
    f"{LLAMA_BUILD}.tar.gz",
    f"{_LLAMA}{LLAMA_BUILD}.tar.gz",
    229_950_281,
    "f8af3ef71741a4f5c74abcc53753a9ff5e83ed108f8a0e170bbee3a729e7d236",
)
CUDA_ARCHIVE = Artifact(
    f"{CUDA_DIR}.tar.gz",
    f"{_LLAMA}{CUDA_DIR}.tar.gz",
    594_379_547,
    "3c9026a42f4ee1b9fd800f715481aa24f8fe4aa0d69540067bb3b7a25e9a75e2",
)
ARTIFACTS = (MODEL_FILE, ENGRAM_FILE, LLAMA_ARCHIVE, CUDA_ARCHIVE)

Say = Callable[[str], None]


class Machine:
    """What this file does to the kernel's machine. The tests pass a fake."""

    proc = Path("/proc")

    def gpus(self) -> list[tuple[int, int]]:
        """(used, free) MiB per GPU."""
        output = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        rows = [line.split(",") for line in output.splitlines() if line.strip()]
        return [(int(used), int(free)) for used, free in rows]

    def free_bytes(self, path: Path) -> int:
        return shutil.disk_usage(path).free

    def ram_available_gb(self) -> float:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 2**20
        return 0.0

    def kill(self, pid: int, sig: int) -> None:
        os.kill(pid, sig)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def clock(self) -> float:
        return time.monotonic()

    def launch(self, args: list[str], log: Path) -> subprocess.Popen[bytes]:
        env = dict(os.environ)
        binary = Path(args[0])
        env["LD_LIBRARY_PATH"] = (
            f"{binary.parent}:{libraries_path(binary)}:{env.get('LD_LIBRARY_PATH', '')}"
        )
        with log.open("ab") as stream:
            return subprocess.Popen(args, stdout=stream, stderr=subprocess.STDOUT, env=env)

    def get(self, path: str, timeout: float) -> dict[str, Any]:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=timeout) as reply:
            data: dict[str, Any] = json.loads(reply.read())
        return data

    def post(self, path: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
        request = urllib.request.Request(
            f"http://127.0.0.1:{PORT}{path}",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            data: dict[str, Any] = json.loads(reply.read())
        return data

    def download(self, url: str, destination: Path) -> None:
        subprocess.run(
            [
                "curl",
                "--location",
                "--fail",
                "--silent",
                "--show-error",
                "--retry",
                "5",
                "--continue-at",
                "-",
                "--output",
                str(destination),
                url,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


# --- files -------------------------------------------------------------------


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(16 * 2**20):
            digest.update(block)
    return digest.hexdigest()


def _marker(directory: Path, item: Artifact) -> Path:
    return directory / f"{item.name}.sha256"


def verified(directory: Path, item: Artifact) -> bool:
    """Checked in this session: the marker is written only after the digest matched."""
    path, marker = directory / item.name, _marker(directory, item)
    return (
        path.is_file()
        and path.stat().st_size == item.size
        and marker.is_file()
        and marker.read_text().strip() == item.sha256
    )


def find_in_input(item: Artifact, input_root: Path | None) -> Path | None:
    """Bounded search under `input_root` for a file matching `item`'s exact name and size."""
    if input_root is None or not input_root.is_dir():
        return None
    queue: deque[tuple[Path, int]] = deque([(input_root, 0)])
    visited = 0
    while queue and visited < INPUT_MAX_DIRS:
        current, depth = queue.popleft()
        visited += 1
        try:
            with os.scandir(current) as stream:
                entries = sorted(stream, key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            if entry.name == item.name:
                with suppress(OSError):
                    if (
                        entry.is_file(follow_symlinks=True)
                        and entry.stat(follow_symlinks=True).st_size == item.size
                    ):
                        return Path(entry.path)
            elif depth < INPUT_MAX_DEPTH:
                with suppress(OSError):
                    if entry.is_dir(follow_symlinks=False):
                        queue.append((Path(entry.path), depth + 1))
    return None


def fetch(
    item: Artifact,
    directory: Path,
    *,
    input_root: Path | None = INPUT_ROOT,
    machine: Machine,
    say: Say,
) -> Path:
    path = directory / item.name
    if verified(directory, item):
        if path.is_symlink():
            say(f"{item.name}: found in Kaggle input (already checked in this session)")
        else:
            say(f"{item.name}: already downloaded in this session")
        return path
    started = machine.clock()
    candidate = find_in_input(item, input_root)
    fell_back = False
    if candidate is not None:
        if sha256_of(candidate) == item.sha256:
            if path.is_symlink() or path.exists():
                path.unlink()
            path.symlink_to(candidate)
            _marker(directory, item).write_text(item.sha256)
            say(
                f"{item.name}: found in Kaggle input "
                f"({item.size / 1e9:.1f} GB, checked in {machine.clock() - started:.0f} s)"
            )
            return path
        say(
            f"{item.name}: Kaggle input file does not match its pinned SHA-256; "
            "falling back to download"
        )
        fell_back = True
    if not (path.is_file() and not path.is_symlink() and path.stat().st_size == item.size):
        if fell_back and machine.free_bytes(directory) < item.size + SCRATCH_MARGIN_BYTES:
            raise RuntimeError(NO_SCRATCH)
        say(f"{item.name}: downloading {item.size / 1e9:.1f} GB")
        part = path.with_name(path.name + ".part")
        try:
            machine.download(item.url, part)
        except Exception:
            raise RuntimeError(DOWNLOAD_FAILED) from None
        if not part.is_file() or part.stat().st_size != item.size:
            if part.is_file() and part.stat().st_size > item.size:
                part.unlink()
            raise RuntimeError(DOWNLOAD_FAILED)
        os.replace(part, path)
    else:
        say(f"{item.name}: already downloaded in this session")
    if sha256_of(path) != item.sha256:
        path.unlink()
        raise RuntimeError(CHECKSUM_DIFFERS)
    _marker(directory, item).write_text(item.sha256)
    say(f"Checked {item.name} ({item.size / 1e9:.1f} GB) in {machine.clock() - started:.0f} s")
    return path


def binary_path(directory: Path) -> Path:
    """Unpacked by this file from the checked archive, never from an older folder."""
    return directory / "llama-verified" / LLAMA_DIR / "llama-server"


def libraries_path(binary: Path) -> Path:
    return binary.parent.parent / CUDA_DIR


def unpack_llama(directory: Path) -> Path:
    binary = binary_path(directory)
    libraries = libraries_path(binary)
    if not all((libraries / name).is_file() for name in CUDA_LIBRARIES):
        # Moved into place whole: a stopped unpacking must not leave a cut library.
        unpacking = directory / "unpacking"
        with tarfile.open(directory / CUDA_ARCHIVE.name) as archive:
            archive.extractall(unpacking, filter="data")
        shutil.rmtree(libraries, ignore_errors=True)
        libraries.parent.mkdir(parents=True, exist_ok=True)
        os.replace(unpacking / CUDA_DIR, libraries)
    if binary.is_file():
        return binary
    with tarfile.open(directory / LLAMA_ARCHIVE.name) as archive:
        archive.extractall(directory / "llama-verified", filter="data")
    if not binary.is_file():
        raise RuntimeError(SERVER_MISSING)
    binary.chmod(0o755)
    return binary


def fetch_all(
    directory: Path = ROOT,
    *,
    input_root: Path | None = INPUT_ROOT,
    machine: Machine | None = None,
    say: Say = print,
) -> None:
    """Stage and check every file. Touches no model, so it runs before any unload."""
    machine = machine or Machine()
    if len(machine.gpus()) != GPU_COUNT:
        raise RuntimeError(NEEDS_TWO_GPUS)
    directory.mkdir(parents=True, exist_ok=True)
    needed = 0
    for item in ARTIFACTS:
        if verified(directory, item) or find_in_input(item, input_root) is not None:
            continue
        path = directory / item.name
        existing = path.stat().st_size if path.is_file() and not path.is_symlink() else 0
        needed += max(0, item.size - existing)
    if needed and machine.free_bytes(directory) < needed + SCRATCH_MARGIN_BYTES:
        raise RuntimeError(NO_SCRATCH)
    for item in ARTIFACTS:
        fetch(item, directory, input_root=input_root, machine=machine, say=say)
    unpack_llama(directory)


# --- processes and memory ----------------------------------------------------


#: llama-server's `--parallel`. With `--kv-unified` the slots share one cache of
#: the whole context, so a single request may still use all of it. Owner's
#: request of 2026-12-13. Must equal `kaggle_qwen4_helper.SERVER_SLOTS`; this
#: file cannot import it.
PARALLEL_SLOTS = 4


def server_args(binary: Path, model: Path, context: int, port: int = PORT) -> list[str]:
    return [
        str(binary), "--model", str(model), "--host", "127.0.0.1", "--port", str(port),
        "--ctx-size", str(context), "--parallel", str(PARALLEL_SLOTS),
        "--split-mode", "layer", "--tensor-split", "1,1", "--n-gpu-layers", "all",
        "--load-mode", "mmap", "--lazy-mode", "on", "-ot", "per_layer_token_embd=CPU",
        "--reasoning", "off", "--alias", ALIAS, "--kv-unified",
    ]  # fmt: skip


def running_servers(proc: Path) -> list[tuple[int, list[str]]]:
    found = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue  # it exited while being read
        args = [part.decode("utf-8", errors="replace") for part in raw.split(b"\0") if part]
        if args and args[0].endswith("llama-server"):
            found.append((int(entry.name), args))
    return found


def _wait_released(machine: Machine) -> None:
    deadline = machine.clock() + RELEASE_TIMEOUT_S
    while not all(used <= RELEASED_MIB for used, _ in machine.gpus()):
        if machine.clock() >= deadline:
            raise RuntimeError(MEMORY_NOT_RELEASED)
        machine.sleep(1)


def stop_servers(*, machine: Machine | None = None) -> None:
    """Every llama-server on the machine: there is room on the GPUs for one model."""
    machine = machine or Machine()
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid, _ in running_servers(machine.proc):
            with suppress(ProcessLookupError):
                machine.kill(pid, sig)
        deadline = machine.clock() + STOP_TIMEOUT_S
        while running_servers(machine.proc) and machine.clock() < deadline:
            machine.sleep(1)
        if not running_servers(machine.proc):
            break
    _wait_released(machine)


def _busy(namespace: dict[str, Any], name: str) -> bool:
    helper = namespace.get(name)
    if helper is None:
        return False
    busy = getattr(helper, "busy", None)
    if callable(busy):
        return bool(busy())
    # The 27B helper's queue: queued, generating, or waiting to be collected.
    agents = getattr(getattr(helper, "submit", None), "__self__", None)
    return bool(getattr(agents, "requests", None))


QWEN27_NAMES = (
    "jobrunner_qwen38_complete",
    "jobrunner27_engine",
    "jobrunner27_tokenizer",
    "jobrunner27_identity",
)
QWEN4_NAMES = ("jobrunner_qwen4_complete", "jobrunner4_identity")


def release_27b(
    namespace: dict[str, Any], *, machine: Machine | None = None, say: Say = print
) -> None:
    """Close 27B's engines once it is idle; its saved dataset files are left alone."""
    if not any(name in namespace for name in QWEN27_NAMES):
        return
    machine = machine or Machine()
    if _busy(namespace, "jobrunner_qwen38_complete"):
        raise RuntimeError(MODEL_BUSY)
    agents = getattr(
        getattr(namespace.get("jobrunner_qwen38_complete"), "submit", None), "__self__", None
    )
    engine = namespace.get("jobrunner27_engine")
    engines = [slot.engine for slot in getattr(agents, "rewrites", [])] + [engine]
    aliases = [name for name, value in namespace.items() if engine is not None and value is engine]
    for name in (*QWEN27_NAMES, *aliases):
        namespace.pop(name, None)
    for each in engines:
        close = getattr(each, "close", None)
        if callable(close):
            close()
    pool = getattr(agents, "pool", None)
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)
    gc.collect()
    torch = sys.modules.get("torch")
    if torch is not None and torch.cuda.is_initialized():
        torch.cuda.empty_cache()
    _wait_released(machine)
    say("Released Qwen 27B from the GPUs; its saved files are kept.")


def release_qwen4(
    namespace: dict[str, Any], *, machine: Machine | None = None, say: Say = print
) -> None:
    """Stop the server once its helper is idle; the downloaded files stay for this session."""
    machine = machine or Machine()
    if _busy(namespace, "jobrunner_qwen4_complete"):
        raise RuntimeError(MODEL_BUSY)
    for name in QWEN4_NAMES:
        namespace.pop(name, None)
    stop_servers(machine=machine)
    say("Stopped Qwen4 35B-A3B; its files are kept for this session.")


# --- start -------------------------------------------------------------------


def _healthy(machine: Machine) -> bool:
    try:
        return machine.get("/health", 5).get("status") == "ok"
    except Exception:
        return False


def _wait_healthy(machine: Machine, process: Any) -> float:
    started = machine.clock()
    while machine.clock() - started < START_TIMEOUT_S:
        if process.poll() is not None:
            raise RuntimeError(SERVER_EXITED)
        if _healthy(machine):
            return machine.clock() - started
        machine.sleep(2)
    raise RuntimeError(SERVER_SLOW)


def _on_gpus(machine: Machine) -> bool:
    """llama-server answers from the processor, without an error, when CUDA will not load."""
    return all(used > RELEASED_MIB for used, _ in machine.gpus())


def _ask(machine: Machine, question: str, timeout: float) -> tuple[str, float]:
    started = machine.clock()
    reply = machine.post(
        "/v1/chat/completions",
        {
            "messages": [{"role": "user", "content": question}],
            "max_tokens": 16,
            "temperature": 0.0,
            "chat_template_kwargs": {"enable_thinking": False},
        },
        timeout,
    )
    answer = (reply["choices"][0]["message"].get("content") or "").strip()
    return answer, machine.clock() - started


def start(
    namespace: dict[str, Any],
    context: int,
    *,
    directory: Path = ROOT,
    machine: Machine | None = None,
    say: Say = print,
) -> dict[str, Any]:
    """Serve the checked files at `context` tokens; reuse a server started the same way."""
    machine = machine or Machine()
    if any(name in namespace for name in QWEN27_NAMES):
        raise RuntimeError(STILL_LOADED_27B)
    if len(machine.gpus()) != GPU_COUNT:
        raise RuntimeError(NEEDS_TWO_GPUS)
    if not all(verified(directory, item) for item in ARTIFACTS):
        raise RuntimeError(NOT_FETCHED)
    args = server_args(unpack_llama(directory), directory / MODEL_FILE.name, context)
    loading = 0.0
    serving = [argv for _, argv in running_servers(machine.proc)] == [args]
    if not serving or not _healthy(machine) or not _on_gpus(machine):
        release_qwen4(namespace, machine=machine, say=lambda line: None)
        loading = _wait_healthy(machine, machine.launch(args, directory / "server.log"))
        if not _on_gpus(machine):
            stop_servers(machine=machine)
            raise RuntimeError(NOT_ON_GPUS)
    (first, first_s), (second, second_s) = (
        _ask(machine, CHECKS[0][0], FIRST_ANSWER_TIMEOUT_S),
        _ask(machine, CHECKS[1][0], ANSWER_TIMEOUT_S),
    )
    if (first, second) != (CHECKS[0][1], CHECKS[1][1]):
        raise RuntimeError(WRONG_ANSWER)
    free = [free for _, free in machine.gpus()]
    say(
        f"Loaded Qwen4 35B-A3B at {context} tokens in {loading:.0f} s; first answer "
        f"{first_s:.1f} s, second {second_s:.2f} s; RAM available "
        f"{machine.ram_available_gb():.1f} GB; GPU free {free[0]} and {free[1]} MiB"
    )
    return {
        "model": MODEL,
        "gpu_count": GPU_COUNT,
        "thinking": False,
        "context_tokens": context,
        "model_sha256": MODEL_FILE.sha256,
        "engram_sha256": ENGRAM_FILE.sha256,
        "port": PORT,
    }
