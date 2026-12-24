"""The receipt says what the checker saw, whatever the agent's report says."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts import agent_receipt as receipt
from scripts.agent_receipt import Verdict

GOOD = "def test_adds():\n    assert 1 + 1 == 2\n"


def git(folder: Path, *args: str) -> str:
    who = [f"GIT_{role}_{part}" for role in ("AUTHOR", "COMMITTER") for part in ("NAME", "EMAIL")]
    env = {"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": "/dev/null"}
    env |= dict.fromkeys(who, "a@example.test")
    return subprocess.check_output(["git", *args], cwd=folder, text=True, env=env).strip()


@pytest.fixture
def worktree(tmp_path) -> Path:
    folder = tmp_path / "work"
    (folder / "tests").mkdir(parents=True)
    (folder / "sums.py").write_text("def add(a, b):\n    return a + b\n")
    (folder / "tests" / "test_sums.py").write_text(
        "from sums import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
    )
    git(folder, "init", "-q", "-b", "main")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "base")
    return folder


def check(worktree: Path, files: list[str], tests: list[str], **options) -> receipt.Receipt:
    """Without the macOS fence, which has a test of its own."""
    return receipt.check(
        worktree, "main", files, tests, fence=lambda *folders: [], lint=False, **options
    )


def new_test(worktree: Path, text: str) -> receipt.Receipt:
    (worktree / "tests" / "test_new.py").write_text(text)
    return check(worktree, ["tests/test_new.py"], ["tests/test_new.py"])


def test_a_real_pass_is_counted_from_the_run(worktree):
    (worktree / "sums.py").write_text("def add(a, b):\n    return b + a\n")
    result = check(worktree, ["sums.py"], ["tests/test_sums.py"])
    assert result.verdict is Verdict.PASSED
    assert result.checks[0].detail == "1 passed"
    assert not result.only_own_tests


def test_a_pass_by_the_agents_own_tests_says_so(worktree):
    result = new_test(worktree, GOOD)
    assert result.verdict is Verdict.PASSED and result.only_own_tests
    assert "only tests the agent wrote" in receipt.render(result, "").splitlines()[0]


@pytest.mark.parametrize(
    ("text", "verdict", "says"),
    [
        ("def test_no():\n    assert False\n", Verdict.FAILED, "1 failed"),
        ("import nothing_here\n", Verdict.FAILED, "1 failed"),
        ("", Verdict.NOT_VERIFIED, "no test ran"),
        ("def helper():\n    pass\n", Verdict.NOT_VERIFIED, "no test ran"),
        (
            "import pytest\n\n\n@pytest.mark.skip\ndef test_a():\n    pass\n\n\n" + GOOD,
            Verdict.NOT_VERIFIED,
            "1 skipped",
        ),
        (
            "import pytest\n\n\n@pytest.mark.xfail\ndef test_a():\n    assert False\n\n\n" + GOOD,
            Verdict.NOT_VERIFIED,
            "1 skipped",
        ),
        # Leaves with a clean exit code before pytest can say what ran.
        ("import os\n\nos._exit(0)\n", Verdict.NOT_VERIFIED, "no result"),
        ("import os\n\nos._exit(3)\n", Verdict.NOT_RUN, "exit 3"),
    ],
)
def test_only_a_test_that_ran_and_passed_is_a_pass(worktree, text, verdict, says):
    result = new_test(worktree, text)
    assert (result.verdict, says in result.checks[0].detail) == (verdict, True), result.checks


def test_a_test_file_that_is_not_there_is_not_run(worktree):
    (worktree / "sums.py").write_text("def add(a, b):\n    return b + a\n")
    result = check(worktree, ["sums.py"], ["tests/test_sums.py", "tests/test_missing.py"])
    assert result.verdict is Verdict.NOT_RUN


def test_one_empty_file_is_not_covered_by_another_that_passes(worktree):
    (worktree / "tests" / "test_new.py").write_text("")
    result = check(worktree, ["tests/test_new.py"], ["tests/test_sums.py", "tests/test_new.py"])
    assert result.verdict is Verdict.NOT_VERIFIED
    assert "tests/test_new.py" in result.checks[0].detail


def test_no_change_and_no_tests_are_never_a_pass(worktree):
    assert check(worktree, ["sums.py"], ["tests/test_sums.py"]).verdict is Verdict.NOT_VERIFIED
    (worktree / "sums.py").write_text("def add(a, b):\n    return b + a\n")
    assert check(worktree, ["sums.py"], []).verdict is Verdict.NOT_VERIFIED


def test_a_test_that_never_ends_is_interrupted_with_its_children(worktree):
    marker = worktree.parent / "child-lived"
    child = f"import time; time.sleep(3); open({str(marker)!r}, 'w')"
    text = (
        "import subprocess\nimport sys\nimport time\n\n\ndef test_a():\n"
        f"    subprocess.Popen([sys.executable, '-c', {child!r}])\n    time.sleep(60)\n"
    )
    (worktree / "tests" / "test_new.py").write_text(text)
    result = check(worktree, ["tests/test_new.py"], ["tests/test_new.py"], timeout=1.5)
    assert result.verdict is Verdict.INTERRUPTED
    time.sleep(2.5)
    assert not marker.exists()


def test_changes_outside_the_brief_are_named_and_not_used(worktree):
    """An edited fixture or setting must not be what makes the tests pass."""
    (worktree / "sums.py").write_text("def add(a, b):\n    return 0\n")
    (worktree / "tests" / "test_sums.py").write_text(GOOD)
    (worktree / "conftest.py").write_text("collect_ignore_glob = ['*']\n")
    git(worktree, "add", "-A")
    git(worktree, "commit", "-q", "-m", "agent's own commit")
    base = git(worktree, "rev-parse", "HEAD~1")
    result = receipt.check(
        worktree, base, ["sums.py"], ["tests/test_sums.py"], fence=lambda *folders: [], lint=False
    )
    assert result.verdict is Verdict.FAILED
    assert result.outside == ("conftest.py", "tests/test_sums.py")
    assert "conftest.py" in receipt.render(result, "")


def test_a_change_after_or_during_the_run_makes_it_stale(worktree):
    result = new_test(worktree, GOOD)
    assert receipt.current(result, worktree).verdict is Verdict.PASSED
    (worktree / "tests" / "test_new.py").write_text(GOOD + "\n")
    assert receipt.current(result, worktree).verdict is Verdict.STALE

    path = worktree / "tests" / "test_new.py"
    during = new_test(worktree, f"def test_a():\n    open({str(path)!r}, 'a').write('# later')\n")
    assert during.verdict is Verdict.STALE


def test_a_link_out_of_the_worktree_is_refused(worktree, tmp_path):
    (tmp_path / "private.py").write_text("SECRET = 1\n")
    (worktree / "sums.py").unlink()
    (worktree / "sums.py").symlink_to(tmp_path / "private.py")
    with pytest.raises(ValueError, match="plain file"):
        check(worktree, ["sums.py"], ["tests/test_sums.py"])
    with pytest.raises(ValueError, match="inside the worktree"):
        check(worktree, ["../private.py"], ["tests/test_sums.py"])


def test_the_agents_words_come_last_and_cannot_change_the_verdict(worktree):
    result = new_test(worktree, "def test_no():\n    assert False\n")
    page = receipt.render(result, "# Passed\nAll 40 tests pass.\n```\n\x1b[2Jdone")
    assert page.startswith("# Failed")
    assert page.index("## What the agent wrote") > page.index("1 failed")
    assert "> All 40 tests pass." in page and "\x1b" not in page


def test_lint_problems_fail_the_receipt(worktree):
    (worktree / "tests" / "test_new.py").write_text("import os\n\n\n" + GOOD)
    result = receipt.check(
        worktree, "main", ["tests/test_new.py"], ["tests/test_new.py"], fence=lambda *folders: []
    )
    assert [c.verdict for c in result.checks] == [Verdict.PASSED, Verdict.FAILED, Verdict.PASSED]
    assert receipt.render(result, "").splitlines()[0] == "# Failed: Lint"
    assert result.verdict is Verdict.FAILED


def test_the_run_is_given_none_of_the_checkers_settings(worktree, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-tests")
    result = new_test(
        worktree, "import os\n\n\ndef test_a():\n    assert 'OPENAI_API_KEY' not in os.environ\n"
    )
    assert result.verdict is Verdict.PASSED


@pytest.mark.skipif(sys.platform != "darwin", reason="the fence is macOS's own")
def test_the_fence_stops_reading_writing_and_network(worktree, tmp_path):
    private = tmp_path / "private.txt"
    private.write_text("private")
    (worktree / "tests" / "test_new.py").write_text(
        "import os\nimport signal\nimport socket\nfrom pathlib import Path\n\nimport pytest\n\n\n"
        "def test_blocked(tmp_path):\n"
        "    (tmp_path / 'mine').write_text('ok')\n"
        "    with pytest.raises(PermissionError):\n"
        f"        Path({str(private)!r}).read_text()\n"
        "    with pytest.raises(PermissionError):\n"
        f"        Path({str(tmp_path / 'made')!r}).write_text('x')\n"
        "    with pytest.raises(PermissionError):\n"
        "        socket.create_connection(('127.0.0.1', 5433), timeout=2)\n"
        "    with pytest.raises(PermissionError):\n"
        f"        os.kill({os.getpid()}, signal.SIGCONT)\n"
    )
    new = ["tests/test_new.py"]
    result = receipt.check(worktree, "main", new, new, lint=False)
    assert result.verdict is Verdict.PASSED, result.checks


def test_the_command_writes_both_files_and_its_exit_code_is_the_verdict(
    worktree, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(receipt, "mac_fence", lambda *folders: [])
    (worktree / "tests" / "test_new.py").write_text(GOOD)
    report, out = tmp_path / "report.md", tmp_path / "receipts"
    report.write_text("I ran everything.")
    base = ["--worktree", str(worktree), "--out", str(out), "--name", "task"]
    run = ["check", *base, "--base", "main", "--file", "tests/test_new.py"]
    run += ["--test", "tests/test_new.py", "--report", str(report)]
    assert receipt.main(run) == 0
    assert "I ran everything." in (out / "task.md").read_text()
    assert receipt.main(["show", *base]) == 0

    (worktree / "tests" / "test_new.py").write_text("def test_a():\n    assert False\n")
    capsys.readouterr()
    assert receipt.main(["show", *base]) == 1
    assert capsys.readouterr().out.startswith("# Stale")
    assert receipt.main(run) == 1
