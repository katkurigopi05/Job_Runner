"""The Colab notebook embeds on a TPU when the runtime has one, and on a GPU when not.

Owner, 2026-12-09: "check the availability of tpu if its available we will use
it else we will go with gpu". Colab often has no TPU free, and a notebook cannot
change its own runtime, so the same notebook has to run on whichever the owner
could get. The TPU stays first: the whole index was embedded on one, in
bfloat16. A GPU uses bfloat16 only where it is native, since
`torch.cuda.is_bf16_supported()` also counts a T4's slow emulation.
"""

from __future__ import annotations

import json
from pathlib import Path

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
