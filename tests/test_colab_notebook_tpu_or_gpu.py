"""The Colab notebook embeds on a TPU when the runtime has one, and on a GPU when not.

Owner, 2026-12-09: "check the availability of tpu if its available we will use
it else we will go with gpu". Colab often has no TPU free, and a notebook cannot
change its own runtime, so the same notebook has to run on whichever the owner
could get. The TPU stays first: the whole index was embedded on one, in
bfloat16. A GPU uses bfloat16 only where it is native, since
`torch.cuda.is_bf16_supported()` also counts a T4's slow emulation.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

NOTEBOOK = Path(__file__).resolve().parent.parent / "scripts" / "colab" / "qwen_embed_batch.ipynb"


def _code() -> list[str]:
    cells = json.loads(NOTEBOOK.read_text())["cells"]
    return ["".join(cell["source"]) for cell in cells if cell["cell_type"] == "code"]


def _cell_with(text: str) -> str:
    (cell,) = [cell for cell in _code() if text in cell]
    return cell


def _script() -> str:
    return _cell_with("%%writefile").split("\n", 1)[1]


def test_it_takes_a_tpu_first_and_a_gpu_only_without_one():
    check = _cell_with("FACTS ")
    tpu, gpu = check.index('ACCEL = "tpu"'), check.index('ACCEL = "gpu"')
    assert tpu < gpu
    assert "nvidia-smi" in check
    assert "raise RuntimeError" in check[gpu:], "neither accelerator stops the notebook"


def test_every_colab_notebook_runs_on_a_tpu_or_a_gpu():
    """Owner, 2026-12-24: a Colab file is always for both."""
    notebooks = sorted(NOTEBOOK.parent.glob("*.ipynb"))
    assert NOTEBOOK in notebooks
    for notebook in notebooks:
        cells = json.loads(notebook.read_text())["cells"]
        code = "\n".join("".join(cell["source"]) for cell in cells if cell["cell_type"] == "code")
        for accelerator in ("tpu", "gpu"):
            assert f'ACCEL = "{accelerator}"' in code, f"{notebook.name} has no {accelerator} path"


def test_colab_asks_for_a_tpu_when_the_notebook_opens():
    assert json.loads(NOTEBOOK.read_text())["metadata"]["accelerator"] == "TPU"


def test_the_script_runs_on_the_accelerator_the_first_cell_found():
    run = _cell_with("subprocess.Popen")
    assert "JR_ACCEL=ACCEL" in run
    script = _script()
    assert 'os.environ["JR_ACCEL"]' in script
    assert 'torch.device("tpu")' in script
    assert 'torch.device("cuda:0")' in script


def test_a_gpu_uses_bfloat16_only_where_it_is_native():
    script = _script()
    assert "get_device_capability(0) >= (8, 0)" in script
    assert "is_bf16_supported()" not in script.replace("torch.cuda.is_bf16_supported() counts", "")
    assert "torch.float16" in script, "a T4 embeds in float16"


def test_a_tpu_batch_keeps_one_shape():
    script = _script()
    assert "B, TOKENS_PER_BATCH = 64, None" in script
    assert "pad = B - len(idx) if B else 0" in script


def test_only_the_tpu_installs_torch_tpu():
    install = _cell_with("def install_tpu")
    assert 'PY = "/tmp/tt/bin/python" if ACCEL == "tpu" else sys.executable' in install
    assert "def install_gpu" in install
    assert 'if ACCEL == "tpu":\n    install_tpu()\nelse:\n    install_gpu()' in install


# --------------------------------------------------------------------------
# A GPU runtime whose image has a CPU-only torch
# --------------------------------------------------------------------------
# The GPU path took Colab's torch as it was and stopped at "Torch not compiled
# with CUDA enabled" when it had no CUDA. It now installs a CUDA build first.
# These run the install cell's own functions against a fake runtime:
# nvidia-smi names the driver's CUDA, and torch has CUDA once a wheel from an
# index the fake offers is installed.


class _GpuRuntime:
    def __init__(self, driver: str = "12.8", offered=("cu128", "cu126"), cuda: bool = False):
        self.driver, self.offered, self.cuda = driver, set(offered), cuda
        self.tried: list[str] = []
        self.printed: list[str] = []

    def sh(self, args, timeout=1800):
        if args == ["nvidia-smi"]:
            return f"| Driver Version: 550.54.15   CUDA Version: {self.driver} |"
        if "--index-url" in args:
            tag = args[-1].rstrip("/").rsplit("/", 1)[1]
            self.tried.append(tag)
            if tag not in self.offered:
                raise RuntimeError(f"No matching distribution found for torch ({tag})")
            self.cuda = True
            return ""
        if "get_device_name" in args[-1]:
            if not self.cuda:
                raise RuntimeError("AssertionError: Torch not compiled with CUDA enabled")
            return "Tesla T4\n"
        return ""

    def run(self, args, **kwargs):
        return SimpleNamespace(returncode=0, stdout=f"{self.cuda}\n", stderr="")

    def versions(self, names=()):
        return {"torch": "2.14.1+cu128" if self.cuda else "2.14.1+cpu", "transformers": "5.24.1"}


def _install_gpu(runtime: _GpuRuntime):
    cell = _cell_with("def install_gpu")
    wanted = [
        node
        for node in ast.parse(cell).body
        if (isinstance(node, ast.FunctionDef) and node.name in {"install_gpu", "cuda_torch"})
        or (isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "CUDA_BUILDS")
    ]
    namespace = {
        "PY": "python",
        "GPU_PACKAGES": ("torch", "transformers"),
        "re": re,
        "sh": runtime.sh,
        "versions": runtime.versions,
        "subprocess": SimpleNamespace(run=runtime.run),
        "print": lambda *parts, **_: runtime.printed.append(" ".join(map(str, parts))),
    }
    exec(compile(ast.Module(body=wanted, type_ignores=[]), str(NOTEBOOK), "exec"), namespace)
    return namespace["install_gpu"]


def test_a_gpu_with_cpu_only_torch_gets_the_newest_cuda_build_its_driver_runs():
    runtime = _GpuRuntime(driver="12.8")
    _install_gpu(runtime)()
    assert runtime.tried == ["cu128"], "CUDA 13.0 is newer than this driver"
    assert runtime.cuda
    assert any("Tesla T4" in line for line in runtime.printed)


def test_a_gpu_whose_torch_has_cuda_installs_nothing():
    runtime = _GpuRuntime(cuda=True)
    _install_gpu(runtime)()
    assert runtime.tried == []


def test_a_cuda_build_the_index_no_longer_offers_falls_back_to_an_older_one():
    runtime = _GpuRuntime(driver="13.0", offered=("cu126",))
    _install_gpu(runtime)()
    assert runtime.tried == ["cu130", "cu128", "cu126"]
    assert runtime.cuda


def test_no_cuda_build_stops_the_notebook_with_a_reason():
    runtime = _GpuRuntime(driver="12.8", offered=())
    with pytest.raises(RuntimeError, match="No CUDA build of torch"):
        _install_gpu(runtime)()


# --------------------------------------------------------------------------
# A session whose runtime type changed without a fresh connect
# --------------------------------------------------------------------------
# 2026-12-10: cell 1 had set ACCEL = "gpu", the owner switched the runtime type,
# and the same CPU session kept running. Cell 3 then failed deep inside torch
# ("Torch not compiled with CUDA enabled", later "No such file: nvidia-smi"),
# which read as a broken torch, not a missing GPU.


def _still_there(accel: str, *, nvidia_smi: bool, dev: list[str], vfio: list[str] | None):
    cell = _cell_with("def install_gpu")
    (node,) = [
        n
        for n in ast.parse(cell).body
        if isinstance(n, ast.FunctionDef) and n.name == "accelerator_still_there"
    ]

    def listdir(path):
        return list(vfio or []) + ["vfio"] if path == "/dev/vfio" else dev

    namespace = {
        "ACCEL": accel,
        "shutil": SimpleNamespace(which=lambda name: "/usr/bin/nvidia-smi" if nvidia_smi else None),
        "os": SimpleNamespace(
            listdir=listdir,
            path=SimpleNamespace(isdir=lambda path: path == "/dev/vfio" and vfio is not None),
        ),
    }
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(NOTEBOOK), "exec"), namespace)
    return namespace["accelerator_still_there"]()


def test_a_gpu_session_that_lost_its_gpu_is_caught_before_installing():
    assert _still_there("gpu", nvidia_smi=True, dev=[], vfio=None)
    assert not _still_there("gpu", nvidia_smi=False, dev=[], vfio=None)


def test_a_tpu_session_needs_a_chip_under_dev():
    assert _still_there("tpu", nvidia_smi=False, dev=["accel0"], vfio=None)
    assert _still_there("tpu", nvidia_smi=False, dev=[], vfio=["0"])
    assert not _still_there("tpu", nvidia_smi=False, dev=["null"], vfio=[])


def test_the_install_cell_says_what_to_do_when_it_is_gone():
    cell = _cell_with("def install_gpu")
    check, install = (
        cell.index("if not accelerator_still_there():"),
        cell.index("install_tpu()\nelse"),
    )
    assert check < install
    assert "Disconnect and delete runtime" in cell[check:install]
