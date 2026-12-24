from pathlib import Path

from scripts import agent_receipt


def test_colour_codes_removed_words_stay():
    raw = b"\x1b[31mhello\x1b[0m world\x1b[1;32mfoo\x1b[0m"
    result = agent_receipt._readable(raw, Path("/tmp/copy"))
    assert "hello" in result
    assert "world" in result
    assert "foo" in result
    assert "\x1b" not in result


def test_bell_removed_tab_newline_stay():
    raw = b"before\x07after\ttab\nnewline"
    result = agent_receipt._readable(raw, Path("/tmp/copy"))
    assert "\x07" not in result
    assert "\t" in result
    assert "\n" in result
    assert "before" in result
    assert "after" in result


def test_copy_folder_stripped_from_path():
    raw = b"file at /tmp/copy/tests/a.py found"
    result = agent_receipt._readable(raw, Path("/tmp/copy"))
    assert "/tmp/copy/" not in result
    assert "tests/a.py" in result


def test_home_folder_becomes_tilde():
    home = str(Path.home())
    raw = f"path {home}/documents/file.txt end".encode()
    result = agent_receipt._readable(raw, Path("/tmp/copy"))
    assert home not in result
    assert "~" in result


def test_only_last_output_lines_kept():
    lines = [f"line{i}" for i in range(agent_receipt.OUTPUT_LINES + 20)]
    raw = "\n".join(lines).encode()
    result = agent_receipt._readable(raw, Path("/tmp/copy"))
    result_lines = result.strip().splitlines()
    assert len(result_lines) <= agent_receipt.OUTPUT_LINES
    assert result_lines[-1] == lines[-1]
    assert result_lines[0] == lines[agent_receipt.OUTPUT_LINES * -1]


def test_non_utf8_bytes_do_not_raise():
    raw = b"\xff\xfe\x80valid text\x00\x01"
    result = agent_receipt._readable(raw, Path("/tmp/copy"))
    assert "valid text" in result
