"""The kernel-side Qwen4 runtime: checked files, one server, released GPUs.

The runtime runs on Kaggle; here a fake machine stands in for nvidia-smi,
/proc, llama-server and the network, and the pinned 32 GB files are replaced
by small ones with their own checksums.
"""

from __future__ import annotations

import hashlib
import io
import signal
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from packages.llm import kaggle, kaggle_qwen4
from scripts import kaggle_qwen4_helper as helper
from scripts import kaggle_qwen4_runtime as runtime


def artifact(name: str, content: bytes) -> runtime.Artifact:
    return runtime.Artifact(
        name, f"https://example.test/{name}", len(content), hashlib.sha256(content).hexdigest()
    )


def llama_archive() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        data = b"#!/bin/sh\n"
        info = tarfile.TarInfo(f"{runtime.LLAMA_DIR}/llama-server")
        info.size, info.mode = len(data), 0o755
        archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def cuda_archive() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name in runtime.CUDA_LIBRARIES:
            info = tarfile.TarInfo(f"{runtime.CUDA_DIR}/{name}")
            info.size = 3
            archive.addfile(info, io.BytesIO(b"lib"))
    return buffer.getvalue()


CONTENT = {"model.gguf": b"model weights", "engram.gguf": b"ngram table"}


class FakeMachine:
    """Two T4s, an empty /proc, and a server that loads when launched."""

    def __init__(self, root: Path, files: dict[str, bytes]) -> None:
        self.proc = root / "proc"
        self.proc.mkdir()
        self.files = files
        self.gpu_used = [125, 123]
        self.free = 10**13
        self.now = 0.0
        self.killed: list[tuple[int, int]] = []
        self.launched: list[list[str]] = []
        self.downloads: list[str] = []
        self.asked: list[dict] = []
        self.answers = ["42", "36"]
        self.healthy = False
        self.release_on_kill = True
        self.sees_gpus = True

    def add_process(self, pid: int, args: list[str]) -> None:
        entry = self.proc / str(pid)
        entry.mkdir()
        (entry / "cmdline").write_bytes(b"\0".join(arg.encode() for arg in args) + b"\0")

    def gpus(self) -> list[tuple[int, int]]:
        return [(used, 15360 - used) for used in self.gpu_used]

    def free_bytes(self, path: Path) -> int:
        return self.free

    def ram_available_gb(self) -> float:
        return 27.5

    def kill(self, pid: int, sig: int) -> None:
        self.killed.append((pid, sig))
        for child in (self.proc / str(pid)).iterdir():
            child.unlink()
        (self.proc / str(pid)).rmdir()
        self.healthy = False
        if self.release_on_kill:
            self.gpu_used = [125, 123]

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def clock(self) -> float:
        return self.now

    def launch(self, args: list[str], log: Path) -> SimpleNamespace:
        self.launched.append(args)
        self.add_process(4242, args)
        if self.sees_gpus:
            self.gpu_used = [10245, 9653]
        self.healthy = True
        return SimpleNamespace(poll=lambda: None)

    def get(self, path: str, timeout: float) -> dict:
        if path == "/health" and self.healthy:
            return {"status": "ok"}
        raise OSError("refused")

    def post(self, path: str, body: dict, timeout: float) -> dict:
        assert path == "/v1/chat/completions"
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        self.asked.append(body)
        return {"choices": [{"message": {"content": self.answers.pop(0)}}]}

    def download(self, url: str, destination: Path) -> None:
        self.downloads.append(url)
        destination.write_bytes(self.files[url.rsplit("/", 1)[1]])


@pytest.fixture
def small_files(monkeypatch):
    """Pins for small files, so the real checks run on something this machine can hold."""
    archive, libraries = llama_archive(), cuda_archive()
    files = {
        **CONTENT,
        runtime.LLAMA_ARCHIVE.name: archive,
        runtime.CUDA_ARCHIVE.name: libraries,
    }
    model = artifact("model.gguf", CONTENT["model.gguf"])
    engram = artifact("engram.gguf", CONTENT["engram.gguf"])
    llama = artifact(runtime.LLAMA_ARCHIVE.name, archive)
    cuda = artifact(runtime.CUDA_ARCHIVE.name, libraries)
    monkeypatch.setattr(runtime, "MODEL_FILE", model)
    monkeypatch.setattr(runtime, "ENGRAM_FILE", engram)
    monkeypatch.setattr(runtime, "LLAMA_ARCHIVE", llama)
    monkeypatch.setattr(runtime, "CUDA_ARCHIVE", cuda)
    monkeypatch.setattr(runtime, "ARTIFACTS", (model, engram, llama, cuda))
    return files


@pytest.fixture
def machine(tmp_path, small_files):
    return FakeMachine(tmp_path, small_files)


@pytest.fixture
def directory(tmp_path):
    return tmp_path / "jobrunner-qwen4"


def test_pins_agree_with_the_provider_and_the_helper():
    assert runtime.MODEL == helper.MODEL == kaggle.QWEN4_MODEL
    assert runtime.MODEL_FILE.sha256 == helper.MODEL_SHA256 == kaggle.QWEN4_SHA256
    assert runtime.ENGRAM_FILE.sha256 == helper.ENGRAM_SHA256 == kaggle.QWEN4_ENGRAM_SHA256
    assert runtime.MODEL_FILE.name == helper.MODEL_FILE
    assert runtime.MODEL_FILE.size + runtime.ENGRAM_FILE.size == 32_036_540_704
    assert runtime.HF_REVISION in runtime.MODEL_FILE.url and "/UD-IQ4_XS/" in runtime.MODEL_FILE.url
    assert runtime.LLAMA_ARCHIVE.url.startswith(
        "https://github.com/ggml-org/llama.cpp/releases/download/b13024/"
    )
    assert runtime.LLAMA_ARCHIVE.size == 229_950_281
    assert runtime.CUDA_ARCHIVE.url.endswith(
        f"/{runtime.LLAMA_RELEASE}/cudart-{runtime.LLAMA_ARCHIVE.name}"
    )


def test_fetch_downloads_checks_and_remembers(machine, directory):
    runtime.fetch_all(directory, machine=machine, say=lambda line: None)
    assert len(machine.downloads) == 4
    assert all(runtime.verified(directory, item) for item in runtime.ARTIFACTS)
    assert runtime.binary_path(directory).is_file()
    runtime.fetch_all(directory, machine=machine, say=lambda line: None)
    assert len(machine.downloads) == 4


def test_a_file_that_differs_from_its_pin_is_deleted(machine, directory):
    machine.files = {**machine.files, "engram.gguf": b"tampered!!!"}
    with pytest.raises(RuntimeError, match="does not match its pinned SHA-256"):
        runtime.fetch_all(directory, machine=machine, say=lambda line: None)
    assert not (directory / "engram.gguf").exists()
    assert not runtime.verified(directory, runtime.ENGRAM_FILE)


def test_a_file_already_on_disk_is_checked_not_downloaded_again(machine, directory):
    directory.mkdir()
    (directory / "model.gguf").write_bytes(CONTENT["model.gguf"])
    runtime.fetch(runtime.MODEL_FILE, directory, machine=machine, say=lambda line: None)
    assert machine.downloads == []
    assert runtime.verified(directory, runtime.MODEL_FILE)


def test_a_failed_download_says_to_turn_on_internet(machine, directory):
    def offline(url, destination):
        raise OSError("Could not resolve host")

    machine.download = offline
    with pytest.raises(RuntimeError, match="Internet") as raised:
        runtime.fetch_all(directory, machine=machine, say=lambda line: None)
    assert "resolve" not in str(raised.value)


def test_fetch_refuses_without_two_gpus_or_scratch_space(machine, directory):
    machine.gpu_used = [125]
    with pytest.raises(RuntimeError, match="two T4 GPUs"):
        runtime.fetch_all(directory, machine=machine, say=lambda line: None)
    machine.gpu_used = [125, 123]
    machine.free = 10
    with pytest.raises(RuntimeError, match="free space"):
        runtime.fetch_all(directory, machine=machine, say=lambda line: None)
    assert machine.downloads == []


def test_server_arguments_are_the_owner_tested_ones_at_the_chosen_context(directory):
    args = runtime.server_args(Path("/bin/llama-server"), directory / "model.gguf", 16384)
    pairs = dict(zip(args[1::2], args[2::2], strict=False))
    assert pairs["--host"] == "127.0.0.1"
    assert pairs["--ctx-size"] == "16384" and pairs["--parallel"] == "4"
    assert args[-1] == "--kv-unified"
    assert pairs["--split-mode"] == "layer" and pairs["--tensor-split"] == "1,1"
    assert pairs["--n-gpu-layers"] == "all"
    assert pairs["--load-mode"] == "mmap" and pairs["--lazy-mode"] == "on"
    assert pairs["-ot"] == "per_layer_token_embd=CPU"
    assert pairs["--reasoning"] == "off"


def test_server_slots_match_the_helper_queue():
    """The helper fills as many slots as llama-server has, and checks the count in `/props`."""
    from scripts import kaggle_qwen4_helper as helper

    assert runtime.PARALLEL_SLOTS == helper.SERVER_SLOTS


def fetched(machine, directory) -> None:
    runtime.fetch_all(directory, machine=machine, say=lambda line: None)


def test_start_replaces_a_server_started_with_other_settings(machine, directory):
    fetched(machine, directory)
    machine.add_process(1941, ["/kaggle/tmp/other/llama-server", "--ctx-size", "4096"])
    machine.gpu_used = [10091, 9501]
    said: list[str] = []
    identity = runtime.start({}, 16384, directory=directory, machine=machine, say=said.append)
    assert machine.killed == [(1941, signal.SIGTERM)]
    assert machine.launched == [
        runtime.server_args(runtime.binary_path(directory), directory / "model.gguf", 16384)
    ]
    assert [body["messages"][0]["content"] for body in machine.asked] == [
        "What is 19 plus 23? Reply with just the number.",
        "Compute 17 plus 19. Give only the number.",
    ]
    assert identity == {
        "model": kaggle.QWEN4_MODEL,
        "gpu_count": 2,
        "thinking": False,
        "context_tokens": 16384,
        "model_sha256": runtime.MODEL_FILE.sha256,
        "engram_sha256": runtime.ENGRAM_FILE.sha256,
        "port": runtime.PORT,
    }
    assert said and said[-1].startswith("Loaded Qwen4")
    assert "RAM available 27.5 GB" in said[-1] and "5115 and 5707 MiB" in said[-1]


def test_start_reuses_a_healthy_server_with_the_same_settings(machine, directory):
    fetched(machine, directory)
    args = runtime.server_args(runtime.binary_path(directory), directory / "model.gguf", 16384)
    machine.add_process(4242, args)
    machine.healthy, machine.gpu_used = True, [10245, 9653]
    runtime.start({}, 16384, directory=directory, machine=machine, say=lambda line: None)
    assert machine.killed == [] and machine.launched == []


def test_a_server_running_on_the_processor_is_started_again(machine, directory):
    """Seen 2026-12-23: healthy, right answers, both GPUs empty, 3.7 tokens a second."""
    fetched(machine, directory)
    args = runtime.server_args(runtime.binary_path(directory), directory / "model.gguf", 16384)
    machine.add_process(1941, args)
    machine.healthy = True
    runtime.start({}, 16384, directory=directory, machine=machine, say=lambda line: None)
    assert machine.killed == [(1941, signal.SIGTERM)]
    assert machine.launched == [args]


def test_a_model_that_skips_the_gpus_is_stopped_and_never_called_ready(machine, directory):
    fetched(machine, directory)
    machine.sees_gpus = False
    with pytest.raises(RuntimeError) as failure:
        runtime.start({}, 16384, directory=directory, machine=machine, say=lambda line: None)
    assert str(failure.value) == runtime.NOT_ON_GPUS
    assert runtime.NOT_ON_GPUS in runtime.KNOWN_FAILURES
    assert machine.asked == []
    assert runtime.running_servers(machine.proc) == []


def test_the_server_is_given_its_own_cuda_libraries(machine, directory, monkeypatch):
    """Whatever CUDA the notebook image has: the build needs version 12, the image moved to 13."""
    fetched(machine, directory)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/usr/local/nvidia/lib64")
    seen = {}
    monkeypatch.setattr(
        runtime.subprocess, "Popen", lambda args, **options: seen.update(options["env"])
    )
    binary = runtime.binary_path(directory)
    runtime.Machine().launch([str(binary)], directory / "server.log")

    own, libraries, image = seen["LD_LIBRARY_PATH"].split(":")
    assert (own, image) == (str(binary.parent), "/usr/local/nvidia/lib64")
    assert all((Path(libraries) / name).is_file() for name in runtime.CUDA_LIBRARIES)


def test_libraries_left_half_unpacked_are_unpacked_again(machine, directory):
    fetched(machine, directory)
    folder = runtime.libraries_path(runtime.binary_path(directory))
    (folder / "libcublasLt.so.12").unlink()
    fetched(machine, directory)
    assert (folder / "libcublasLt.so.12").read_bytes() == b"lib"


def test_start_refuses_unchecked_files_and_a_loaded_27b(machine, directory):
    with pytest.raises(RuntimeError, match="not been downloaded and checked"):
        runtime.start({}, 16384, directory=directory, machine=machine, say=lambda line: None)
    fetched(machine, directory)
    with pytest.raises(RuntimeError, match="27B is still loaded"):
        runtime.start(
            {"jobrunner27_engine": object()},
            16384,
            directory=directory,
            machine=machine,
            say=lambda line: None,
        )
    assert machine.launched == []


def test_wrong_check_answers_keep_qwen4_unavailable(machine, directory):
    fetched(machine, directory)
    machine.answers = ["41", "36"]
    with pytest.raises(RuntimeError, match="check questions wrongly"):
        runtime.start({}, 16384, directory=directory, machine=machine, say=lambda line: None)


class Engine:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def loaded_27b(requests: dict) -> tuple[dict, Engine, Engine]:
    engine, rewrite = Engine(), Engine()
    agents = SimpleNamespace(
        requests=requests,
        rewrites=[SimpleNamespace(engine=rewrite)],
        pool=SimpleNamespace(shutdown=lambda **kwargs: None),
    )
    # The 27B helper's `submit` is the queue's bound method.
    complete = SimpleNamespace(submit=SimpleNamespace(__self__=agents))
    namespace = {
        "jobrunner_qwen38_complete": complete,
        "jobrunner27_engine": engine,
        "jobrunner27_tokenizer": object(),
        "jobrunner27_identity": {},
        "llm": engine,
        "QWEN38_BUNDLE_DIR": "/kaggle/input/bundle",
    }
    return namespace, engine, rewrite


def test_27b_answering_a_request_is_not_released(machine):
    namespace, engine, _ = loaded_27b({"key": object()})
    machine.gpu_used = [11000, 11000]
    with pytest.raises(RuntimeError, match="still answering"):
        runtime.release_27b(namespace, machine=machine, say=lambda line: None)
    assert not engine.closed and "jobrunner27_engine" in namespace


def test_idle_27b_is_closed_and_its_memory_confirmed_released(machine):
    namespace, engine, rewrite = loaded_27b({})
    machine.gpu_used = [125, 123]
    runtime.release_27b(namespace, machine=machine, say=lambda line: None)
    assert engine.closed and rewrite.closed
    assert set(namespace) == {"QWEN38_BUNDLE_DIR"}  # the saved files are not touched


def test_27b_memory_that_stays_in_use_stops_the_switch(machine):
    namespace, _, _ = loaded_27b({})
    machine.gpu_used = [11000, 11000]
    with pytest.raises(RuntimeError, match="GPU memory was not released"):
        runtime.release_27b(namespace, machine=machine, say=lambda line: None)


def test_releasing_qwen4_stops_the_server_and_drops_its_helper(machine):
    machine.add_process(4242, ["/x/llama-server", "--port", "18184"])
    machine.gpu_used = [10245, 9653]
    namespace = {
        "jobrunner_qwen4_complete": SimpleNamespace(busy=lambda: False),
        "jobrunner4_identity": {},
    }
    runtime.release_qwen4(namespace, machine=machine, say=lambda line: None)
    assert namespace == {} and machine.killed == [(4242, signal.SIGTERM)]
    busy = {"jobrunner_qwen4_complete": SimpleNamespace(busy=lambda: True)}
    with pytest.raises(RuntimeError, match="still answering"):
        runtime.release_qwen4(busy, machine=machine, say=lambda line: None)


def test_a_server_that_ignores_sigterm_is_killed(machine):
    machine.add_process(4242, ["/x/llama-server"])
    kill = machine.kill

    def stubborn(pid, sig):
        if sig == signal.SIGTERM:
            machine.killed.append((pid, sig))
            return
        kill(pid, sig)

    machine.kill = stubborn
    runtime.stop_servers(machine=machine)
    assert machine.killed == [(4242, signal.SIGTERM), (4242, signal.SIGKILL)]


def test_cells_run_the_runtime_in_a_namespace_of_their_own(tmp_path, monkeypatch):
    fake = tmp_path / "runtime.py"
    fake.write_text(
        "MODEL = 'replaced'\n"
        "def fetch_all():\n    print('fetched')\n"
        "def start(namespace, context):\n    return {'context': context}\n"
    )
    monkeypatch.setattr(kaggle_qwen4, "RUNTIME_FILE", fake)
    kernel: dict = {"MODEL": "the 27B helper's"}
    exec(compile(kaggle_qwen4.fetch_cell(), "cell", "exec"), kernel)
    exec(compile(kaggle_qwen4.start_cell(), "cell", "exec"), kernel)
    assert kernel["MODEL"] == "the 27B helper's"
    assert kernel["jobrunner4_identity"] == {"context": 131072}
    assert {name for name in kernel if not name.startswith("__")} == {
        "MODEL",
        "jobrunner4_identity",
    }


def test_known_failures_are_fixed_sentences():
    assert len(set(kaggle_qwen4.KNOWN_FAILURES)) == len(kaggle_qwen4.KNOWN_FAILURES) >= 8
    for message in kaggle_qwen4.KNOWN_FAILURES:
        assert "{" not in message and "http" not in message
        assert message.endswith(".")


def test_fetch_uses_kaggle_input_checks_once_and_symlinks(
    machine, directory, tmp_path, monkeypatch
):
    input_root = tmp_path / "kaggle-input"
    nested = input_root / "qwen4-ud-iq4-xs" / "UD-IQ4_XS"
    nested.mkdir(parents=True)
    model_src = nested / "model.gguf"
    engram_src = nested / "engram.gguf"
    model_src.write_bytes(CONTENT["model.gguf"])
    engram_src.write_bytes(CONTENT["engram.gguf"])

    real_sha256 = runtime.sha256_of
    hashed: list[Path] = []

    def counting_sha256(path: Path) -> str:
        hashed.append(path)
        return real_sha256(path)

    monkeypatch.setattr(runtime, "sha256_of", counting_sha256)

    lines: list[str] = []
    runtime.fetch_all(directory, input_root=input_root, machine=machine, say=lines.append)

    assert len(machine.downloads) == 2
    assert runtime.LLAMA_ARCHIVE.name in machine.downloads[0]
    assert (directory / "model.gguf").is_symlink()
    assert (directory / "model.gguf").resolve() == model_src.resolve()
    assert (directory / "engram.gguf").is_symlink()
    assert (directory / "engram.gguf").resolve() == engram_src.resolve()
    assert not list(input_root.rglob("*.sha256"))
    assert all(runtime.verified(directory, item) for item in runtime.ARTIFACTS)
    assert any("model.gguf" in line and "found in Kaggle input" in line for line in lines)
    assert any("engram.gguf" in line and "found in Kaggle input" in line for line in lines)
    assert any(runtime.LLAMA_ARCHIVE.name in line and "downloading" in line for line in lines)
    assert len(hashed) == 4

    # A second call in the same session reuses the markers without re-hashing or downloading.
    lines_again: list[str] = []
    runtime.fetch_all(directory, input_root=input_root, machine=machine, say=lines_again.append)
    assert len(machine.downloads) == 2
    assert len(hashed) == 4
    assert any("model.gguf" in line and "found in Kaggle input" in line for line in lines_again)
    assert any(
        runtime.LLAMA_ARCHIVE.name in line and "already downloaded in this session" in line
        for line in lines_again
    )


def test_wrong_checksum_in_kaggle_input_falls_back_to_download(machine, directory, tmp_path):
    input_root = tmp_path / "kaggle-input"
    dataset = input_root / "qwen4-bad"
    dataset.mkdir(parents=True)
    bad_bytes = b"X" * len(CONTENT["engram.gguf"])
    bad_input = dataset / "engram.gguf"
    bad_input.write_bytes(bad_bytes)

    lines: list[str] = []
    runtime.fetch_all(directory, input_root=input_root, machine=machine, say=lines.append)

    assert len(machine.downloads) == 4
    assert not (directory / "engram.gguf").is_symlink()
    assert (directory / "engram.gguf").read_bytes() == CONTENT["engram.gguf"]
    assert bad_input.read_bytes() == bad_bytes
    assert runtime.verified(directory, runtime.ENGRAM_FILE)
    assert any("engram.gguf" in line and "SHA-256" in line for line in lines)
    assert any("engram.gguf" in line and "downloading" in line for line in lines)


def test_fetch_skips_free_space_check_for_files_from_kaggle_input(machine, directory, tmp_path):
    input_root = tmp_path / "kaggle-input"
    dataset = input_root / "qwen4-ok"
    dataset.mkdir(parents=True)
    (dataset / "model.gguf").write_bytes(CONTENT["model.gguf"])
    (dataset / "engram.gguf").write_bytes(CONTENT["engram.gguf"])

    # Exactly enough for llama.cpp and its libraries + margin, less than all four + margin.
    machine.free = (
        runtime.LLAMA_ARCHIVE.size + runtime.CUDA_ARCHIVE.size + runtime.SCRATCH_MARGIN_BYTES
    )
    runtime.fetch_all(directory, input_root=input_root, machine=machine, say=lambda line: None)
    assert len(machine.downloads) == 2
    assert all(runtime.verified(directory, item) for item in runtime.ARTIFACTS)


def test_input_search_is_bounded_and_requires_exact_size(machine, directory, tmp_path):
    input_root = tmp_path / "kaggle-input"
    shallow = input_root / "wrong-size"
    shallow.mkdir(parents=True)
    (shallow / "model.gguf").write_bytes(b"short")

    deep = input_root
    for i in range(runtime.INPUT_MAX_DEPTH + 2):
        deep = deep / f"d{i}"
    deep.mkdir(parents=True)
    (deep / "model.gguf").write_bytes(CONTENT["model.gguf"])

    assert runtime.find_in_input(runtime.MODEL_FILE, input_root) is None


def test_fetch_messages_report_downloading_and_already_downloaded(machine, directory, tmp_path):
    empty_input = tmp_path / "empty-input"
    empty_input.mkdir()

    first: list[str] = []
    runtime.fetch_all(directory, input_root=empty_input, machine=machine, say=first.append)
    assert any("model.gguf" in line and "downloading" in line and "GB" in line for line in first)

    second: list[str] = []
    runtime.fetch_all(directory, input_root=empty_input, machine=machine, say=second.append)
    assert any(
        "model.gguf" in line and "already downloaded in this session" in line for line in second
    )
    assert not any("downloading" in line for line in second)
