"""What a repository's workbooks, notebooks and source files show it uses (2026-12-01).

No test touches the network: workbooks and notebooks are built in memory and
served by a mock transport, as in `test_repo_dependencies.py`.
"""

from __future__ import annotations

import io
import json
import zipfile
import zlib
from datetime import UTC, datetime

import httpx
import pytest

from packages.github.client import GitHubClient, Repository
from packages.github.file_evidence import (
    MIN_WORKBOOK_FORMULAS,
    languages_in,
    notebook_technologies,
    workbook_technologies,
)
from packages.matching.skill_links import project_links
from packages.matching.skill_vocab import find_skills, normalize_skill


def _workbook(*, formulas: int = 0, solver: bool = False) -> bytes:
    """A minimal .xlsx: one sheet with `formulas` formula cells, and Solver's names if asked."""
    names = '<definedName name="solver_opt">Sheet1!$B$1</definedName>' if solver else ""
    cells = "".join(
        f'<c r="A{i}"><f>SUM(B{i}:C{i})</f><v>1</v></c>' for i in range(1, formulas + 1)
    )
    data = '<c r="D1"><v>42</v></c>'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as book:
        book.writestr(
            "xl/workbook.xml", f"<workbook><definedNames>{names}</definedNames></workbook>"
        )
        book.writestr(
            "xl/worksheets/sheet1.xml",
            f"<worksheet><sheetData><row>{cells}{data}</row></sheetData></worksheet>",
        )
    return buffer.getvalue()


def _notebook(*sources: str, kernel: str = "python", cell_type: str = "code") -> str:
    return json.dumps(
        {
            "metadata": {"kernelspec": {"language": kernel, "name": kernel}},
            "cells": [
                {"cell_type": cell_type, "source": source.splitlines(True)} for source in sources
            ],
        }
    )


# --------------------------------------------------------------------------
# Source files
# --------------------------------------------------------------------------


def test_source_files_name_their_language() -> None:
    paths = ["forecast/2_3_SES_optimal.R", "report.Rmd", "scripts/run.sh", "src/app.ts"]

    assert languages_in(paths) == {"R", "Bash", "TypeScript"}


def test_a_tool_config_vendored_code_and_unknown_extensions_name_nothing() -> None:
    paths = ["vite.config.js", "node_modules/lodash/index.js", "data/raw.csv", "Makefile"]

    assert languages_in(paths) == set()


# --------------------------------------------------------------------------
# Workbooks
# --------------------------------------------------------------------------


def test_a_solver_model_is_excel() -> None:
    assert workbook_technologies(_workbook(solver=True)) == {"Excel"}


def test_a_worked_model_is_excel() -> None:
    assert workbook_technologies(_workbook(formulas=MIN_WORKBOOK_FORMULAS)) == {"Excel"}


@pytest.mark.parametrize("formulas", [0, MIN_WORKBOOK_FORMULAS - 1])
def test_a_dataset_is_not_excel_work(formulas: int) -> None:
    assert workbook_technologies(_workbook(formulas=formulas)) == set()


def test_a_file_that_is_not_a_workbook_names_nothing() -> None:
    assert workbook_technologies(b"PK\x03\x04 not really a zip") == set()


# --------------------------------------------------------------------------
# Notebooks
# --------------------------------------------------------------------------


def test_a_notebooks_imports_are_named_through_the_table() -> None:
    notebook = _notebook(
        "import pandas as pd\nimport numpy as np",
        "from sklearn.linear_model import LinearRegression\nimport cv2",
        "import my_course_helpers",
    )

    assert notebook_technologies(notebook) == {"pandas", "NumPy", "scikit-learn", "OpenCV"}


def test_an_r_kernel_is_r() -> None:
    assert notebook_technologies(_notebook("library(forecast)", kernel="R")) == {"R"}


def test_an_import_in_prose_is_not_read() -> None:
    assert notebook_technologies(_notebook("import torch", cell_type="markdown")) == set()


def test_a_notebook_that_will_not_parse_names_nothing() -> None:
    assert notebook_technologies("{not json") == set()


# --------------------------------------------------------------------------
# Reading a repository
# --------------------------------------------------------------------------


def _repo() -> Repository:
    return Repository.from_api(
        {
            "id": zlib.crc32(b"Time-Series"),
            "name": "Time-Series",
            "full_name": "octocat/Time-Series",
            "html_url": "https://github.com/octocat/Time-Series",
            "default_branch": "main",
            "fork": False,
            "pushed_at": datetime(2026, 11, 1, tzinfo=UTC).isoformat(),
        }
    )


def _github(files: dict[str, bytes], fetched: list[str]) -> GitHubClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "raw.githubusercontent.com":
            path = request.url.path.split("/main/", 1)[1]
            fetched.append(path)
            return (
                httpx.Response(200, content=files[path]) if path in files else httpx.Response(404)
            )
        if "/git/trees/" in request.url.path:
            tree = [{"path": p, "type": "blob", "size": len(b)} for p, b in files.items()]
            return httpx.Response(200, json={"tree": tree, "truncated": False})
        return httpx.Response(404)

    return GitHubClient(transport=httpx.MockTransport(handler))


async def test_coursework_is_read_beside_the_dependency_files() -> None:
    fetched: list[str] = []
    client = _github(
        {
            "requirements.txt": b"statsmodels\n",
            "holt.py": b"import statsmodels.api as sm\n",
            "Amtrak_SES_Holts_HW_comp.xlsx": _workbook(solver=True),
            "notebooks/arima.ipynb": _notebook("import pandas as pd").encode(),
            "2_1_MA_centered_trailing.R": b"x <- ts(data)\n",
            "README.md": b"Kafka and Kubernetes are mentioned here, not used",
        },
        fetched,
    )

    found = await client.repository_technologies(_repo())

    assert found == ["Excel", "pandas", "Python", "R", "statsmodels"]
    assert "README.md" not in fetched
    assert "2_1_MA_centered_trailing.R" not in fetched


async def test_workbooks_stop_being_fetched_once_one_shows_excel() -> None:
    fetched: list[str] = []
    client = _github(
        {
            "a_model.xlsx": _workbook(solver=True),
            "b_model.xlsx": _workbook(solver=True),
            "c_biggest_model.xlsx": _workbook(formulas=50),
        },
        fetched,
    )

    assert await client.repository_technologies(_repo()) == ["Excel"]
    assert fetched == ["a_model.xlsx"]


async def test_a_data_only_workbook_backs_nothing() -> None:
    client = _github({"hurricane.xlsx": _workbook(formulas=0)}, [])

    assert await client.repository_technologies(_repo()) == []


# --------------------------------------------------------------------------
# R in the vocabulary
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Proficiency in SQL, R, Python and Tableau.",
        "Experience with Python/R for analysis.",
        "Fluent in R or Python.",
        "Experience with ETL and R/Python.",
        "Statistical tools such as RStudio.",
        "Experience with Python or R programming.",
        "Working proficiency in R, with real experience cleaning data.",
    ],
)
def test_r_is_read_where_it_can_only_be_the_language(text: str) -> None:
    assert "r" in {skill.key for skill in find_skills(text)}


@pytest.mark.parametrize(
    "text",
    [
        "Partner with R&D on the roadmap.",
        "Microsoft(R) Office is required.",
        "Synthesis, P&R, and Signoff.",
        "Where required, HVAC-R/ Mechanical Journeyman.",
        "Denials, working A/R, research, and more.",
        "Experience with SAP R/3 is a plus.",
        "Module 3.2.S/P/R/A documentation.",
        "Grade R students.",
    ],
)
def test_r_as_a_letter_is_not_the_language(text: str) -> None:
    assert "r" not in {skill.key for skill in find_skills(text)}


def test_a_repository_that_shows_r_links_to_the_r_skill() -> None:
    assert normalize_skill("R") == "r"

    class _Project:
        is_fork = False
        language = "Jupyter Notebook"
        dependency_technologies = ["R", "Excel"]

    links = {(skill, origin) for skill, origin, _ in project_links(_Project())}  # type: ignore[arg-type]
    assert {("r", "dependency"), ("excel", "dependency")} <= links
