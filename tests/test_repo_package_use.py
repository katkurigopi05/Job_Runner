"""A declared package is evidence once the repository's own code uses it.

Owner, 2026-12-31: Attorney.AI lists four `llama-index` packages and imports
none, and a résumé tailored for a job came to say it was built "with
LlamaIndex". Nothing here reaches GitHub.
"""

from __future__ import annotations

import io
import json
import tarfile
import zlib

import httpx
import pytest

from packages.github import client as github
from packages.github.client import GitHubClient, RateLimited, Repository
from packages.github.manifests import TECHNOLOGY_NAMES
from packages.github.technology_evidence import TechnologyEvidence
from packages.github.usage import CONFIG_FILES, DRIVER_URLS, MODULES, RUN_TOOLS, configured, uses_in


def _used(path: str, text: str, *declared: str) -> dict[str, int | None]:
    return {use.package: use.line for use in uses_in(path, text, declared)}


# --------------------------------------------------------------------------
# One file
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("package", "line"),
    [
        ("torch", "import torch.nn as nn"),
        ("scikit-learn", "from sklearn.metrics import f1_score"),
        ("opencv-python", "import cv2"),
        ("beautifulsoup4", "from bs4 import BeautifulSoup"),
        ("google-generativeai", "import google.generativeai as genai"),
        ("google-genai", "from google import genai"),
        ("llama-index", "from llama_index.core import VectorStoreIndex"),
        ("databricks-sdk", "from databricks.sdk import WorkspaceClient"),
        ("mediapipe", 'mp = importlib.import_module("mediapipe")'),
        ("asyncpg", 'URL = "postgresql+asyncpg://localhost/app"'),
    ],
)
def test_python_shows_a_use(package: str, line: str) -> None:
    text = f"import os\n\n\ndef load():\n    {line}\n"
    assert _used("src/app.py", text, package) == {package: 5}


@pytest.mark.parametrize(
    "text",
    [
        "# import torch\n",
        '"""Once used `import torch`.\n\nimport torch\n"""\n',
        'NOTE = "import torch"\n',
        "from .torch import helper\n",
        "import torchmetrics\n",
        "def broken(:\n    import torch\n",
    ],
)
def test_a_mention_in_python_is_not_a_use(text: str) -> None:
    assert _used("src/app.py", text, "torch") == {}


def test_google_packages_are_told_apart() -> None:
    text = "from google import genai\n"
    assert _used("a.py", text, "google-genai", "google-generativeai") == {"google-genai": 1}


@pytest.mark.parametrize(
    ("package", "text"),
    [
        ("react", 'import { useState } from "react";'),
        ("@supabase/supabase-js", "import { createClient } from '@supabase/supabase-js'"),
        ("express", "const express = require('express')"),
        ("three", 'import "three/examples/jsm/controls/OrbitControls"'),
        ("recharts", 'const Chart = lazy(() => import("recharts"))'),
    ],
)
def test_javascript_shows_a_use(package: str, text: str) -> None:
    assert _used("web/src/app.tsx", text, package) == {package: 1}


@pytest.mark.parametrize(
    "text",
    [
        '// import React from "react"',
        " * import React from 'react'",
        "import react from '@vitejs/plugin-react'",
        'import { X } from "lucide-react"',
    ],
)
def test_a_neighbour_of_react_is_not_react(text: str) -> None:
    assert _used("web/vite.config.js", text, "react") == {}


def test_rust_and_css_show_a_use() -> None:
    assert _used("src/main.rs", "fn main() {\n    tauri::Builder::default();\n}", "tauri") == {
        "tauri": 2
    }
    assert _used("src/app.css", '@import "tailwindcss";', "tailwindcss") == {"tailwindcss": 1}


def test_a_tool_is_used_where_it_is_run() -> None:
    package_json = '{\n"scripts": {"dev": "vite", "test": "vitest run"},\n"devDependencies": {\n'
    package_json += '"vite": "^5",\n"vitest": "^2",\n"eslint": "^9"}}'
    assert _used("package.json", package_json, "vite", "vitest", "eslint") == {
        "vite": 2,
        "vitest": 2,
    }
    workflow = "steps:\n  - name: Check the dbt project\n  # dbt run\n  - run: python -m pytest\n"
    assert _used(".github/workflows/ci.yml", workflow, "pytest", "dbt-core") == {"pytest": 4}


def test_a_tool_is_used_where_its_config_is() -> None:
    paths = ["web/vite.config.ts", "node_modules/x/jest.config.js", "tests/conftest.py"]
    found = configured(paths, ["vite", "jest", "pytest", "torch"])
    assert {use.package: use.path for use in found} == {
        "vite": "web/vite.config.ts",
        "pytest": "tests/conftest.py",
    }


def test_every_rule_is_for_a_package_in_the_table() -> None:
    named = {*MODULES, *RUN_TOOLS, *CONFIG_FILES, *DRIVER_URLS}
    assert named <= set(TECHNOLOGY_NAMES)


# --------------------------------------------------------------------------
# A repository
# --------------------------------------------------------------------------

ATTORNEY = {
    "backend/pyproject.toml": '[project]\ndependencies = ["llama-index", "fastapi", "torch"]\n',
    "backend/main.py": "from fastapi import FastAPI\n",
    "frontend/package.json": json.dumps({"dependencies": {"react": "^18"}}),
    "README.md": "Built with LlamaIndex: `from llama_index import x`",
}


def _repo() -> Repository:
    return Repository.from_api(
        {
            "id": zlib.crc32(b"Attorney"),
            "name": "Attorney",
            "full_name": "octocat/Attorney",
            "html_url": "https://github.com/octocat/Attorney",
            "default_branch": "main",
            "fork": False,
        }
    )


def _archive(files: dict[str, str]) -> bytes:
    held = io.BytesIO()
    with tarfile.open(fileobj=held, mode="w:gz") as archive:
        for path, text in files.items():
            info = tarfile.TarInfo(f"octocat-Attorney-abc123/{path}")
            info.size = len(text.encode())
            archive.addfile(info, io.BytesIO(text.encode()))
    return held.getvalue()


def _github(
    files: dict[str, str], fetched: list[str], *, archive: httpx.Response | None = None
) -> GitHubClient:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host == "raw.githubusercontent.com":
            name = path.split("/main/", 1)[1]
            fetched.append(name)
            return httpx.Response(200, text=files[name]) if name in files else httpx.Response(404)
        if "/git/trees/" in path:
            tree = [{"path": p, "type": "blob", "size": len(t)} for p, t in files.items()]
            return httpx.Response(200, json={"tree": tree, "truncated": False})
        if "/tarball/" in path:
            fetched.append("archive")
            return archive or httpx.Response(200, content=_archive(files))
        return httpx.Response(404)

    return GitHubClient(transport=httpx.MockTransport(handler))


async def test_a_package_no_code_imports_backs_nothing() -> None:
    fetched: list[str] = []
    citations: list[TechnologyEvidence] = []

    found = await _github(ATTORNEY, fetched).repository_technologies(_repo(), citations=citations)

    assert found == ["FastAPI", "Python"]
    assert "README.md" not in fetched
    cited = {citation.technology: (citation.path, citation.line) for citation in citations}
    assert cited["FastAPI"] == ("backend/main.py", 1)
    assert "LlamaIndex" not in cited


async def test_a_citation_never_copies_the_line_it_points_at() -> None:
    """The line that uses a package can also hold a password."""
    files = {
        "requirements.txt": "asyncpg\npytest\n",
        "db.py": 'URL = "postgresql+asyncpg://app:hunter2@db/app"\n',
        "run.sh": "API_KEY=hunter2 pytest -q\n",
    }
    citations: list[TechnologyEvidence] = []

    await _github(files, []).repository_technologies(_repo(), citations=citations)

    cited = {(c.path, c.line, c.excerpt) for c in citations}
    assert {("db.py", 1, "asyncpg"), ("run.sh", 1, "pytest")} <= cited
    assert "hunter2" not in repr(citations)


async def test_reading_stops_once_every_package_is_placed() -> None:
    fetched: list[str] = []
    files = {
        "requirements.txt": "fastapi\n",
        "a.py": "import fastapi\n",
        **{f"b{n}.py": "x = 1\n" for n in range(5)},
    }

    assert await _github(files, fetched).repository_technologies(_repo()) == ["FastAPI", "Python"]
    assert fetched == ["requirements.txt", "a.py"]


async def test_a_large_repository_is_read_in_one_download() -> None:
    fetched: list[str] = []
    many = {f"src/m{n}.py": "x = 1\n" for n in range(github.MAX_RAW_CODE_FILES + 1)}
    files = {"requirements.txt": "fastapi\ntorch\n", **many, "src/z.py": "import torch\n"}

    found = await _github(files, fetched).repository_technologies(_repo())

    assert found == ["Python", "PyTorch"]
    assert fetched == ["requirements.txt", "archive"]


async def test_a_refused_download_is_raised_and_not_read_as_unused() -> None:
    many = {f"src/m{n}.py": "x = 1\n" for n in range(github.MAX_RAW_CODE_FILES + 1)}
    limit = httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, json={})

    with pytest.raises(RateLimited):
        await _github(
            {"requirements.txt": "torch\n", **many}, [], archive=limit
        ).repository_technologies(_repo())


async def test_a_download_past_the_limit_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "MAX_ARCHIVE_BYTES", 10)
    many = {f"src/m{n}.py": "x = 1\n" for n in range(github.MAX_RAW_CODE_FILES + 1)}

    with pytest.raises(github.GitHubError):
        await _github({"requirements.txt": "torch\n", **many}, []).repository_technologies(_repo())
