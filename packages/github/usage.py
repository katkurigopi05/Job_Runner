"""Which of a repository's declared packages its own code uses.

Added 2026-12-31 at the owner's asking, with CLAUDE.md §2.1 amended the same
day. A dependency file says what a project installs, and that had been enough
to back a résumé line. Attorney.AI lists four `llama-index` packages and
imports none of them, and a tailored résumé came to say it was built "with
LlamaIndex". A package now counts once the repository's own files show a use:

- **An import**, in Python, JavaScript, TypeScript or Rust. Python is parsed,
  so an import inside a string or a comment is not one.
- **A command or its own config file**, for a tool that is run and not
  imported (`RUN_TOOLS`): `pytest` in a workflow, `vite.config.ts`.
- **A connection URL**, for a database driver SQLAlchemy loads by name
  (`postgresql+asyncpg://`).

Nothing is inferred from a README, and a package this cannot place is unused.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from packages.github.manifests import TECHNOLOGY_NAMES, is_project_path

#: What a package is imported as, where that is not its name with `_` for `-`.
MODULES: dict[str, tuple[str, ...]] = {
    "scikit-learn": ("sklearn",),
    "opencv-python": ("cv2",),
    "opencv-python-headless": ("cv2",),
    "beautifulsoup4": ("bs4",),
    "google-generativeai": ("google.generativeai",),
    "google-genai": ("google.genai",),
    "psycopg2-binary": ("psycopg2",),
    "mysqlclient": ("MySQLdb",),
    "mysql-connector-python": ("mysql.connector",),
    "apache-airflow": ("airflow",),
    "kafka-python": ("kafka",),
    "databricks-sdk": ("databricks.sdk",),
    "databricks-connect": ("databricks.connect",),
    "databricks-sql-connector": ("databricks.sql",),
    "llama-index": ("llama_index",),
    "llama-index-core": ("llama_index",),
    "ansible-core": ("ansible",),
}

#: Tools that are run rather than imported: the commands that run them.
RUN_TOOLS: dict[str, tuple[str, ...]] = {
    "pytest": ("pytest",),
    "alembic": ("alembic",),
    "ansible": ("ansible-playbook", "ansible"),
    "ansible-core": ("ansible-playbook", "ansible"),
    "apache-airflow": ("airflow",),
    "dbt-core": ("dbt",),
    "dbt-postgres": ("dbt",),
    "dbt-duckdb": ("dbt",),
    "dbt-snowflake": ("dbt",),
    "dbt-bigquery": ("dbt",),
    "dbt-databricks": ("dbt",),
    "streamlit": ("streamlit",),
    "playwright": ("playwright",),
    "@playwright/test": ("playwright",),
    "next": ("next",),
    "vite": ("vite",),
    "vitest": ("vitest",),
    "jest": ("jest",),
    "eslint": ("eslint",),
    "typescript": ("tsc",),
    "tailwindcss": ("tailwindcss",),
}

#: A tool's own config file, by the start of its name.
CONFIG_FILES: dict[str, tuple[str, ...]] = {
    "pytest": ("pytest.ini", "conftest.py"),
    "alembic": ("alembic.ini",),
    "dbt-core": ("dbt_project.yml",),
    "next": ("next.config.",),
    "vite": ("vite.config.",),
    "vitest": ("vitest.config.",),
    "jest": ("jest.config.",),
    "eslint": ("eslint.config.", ".eslintrc"),
    "typescript": ("tsconfig",),
    "tailwindcss": ("tailwind.config.",),
    "@playwright/test": ("playwright.config.",),
}

#: Drivers SQLAlchemy loads from a connection URL.
DRIVER_URLS: dict[str, str] = {
    "asyncpg": "+asyncpg",
    "psycopg": "+psycopg:",
    "psycopg2": "+psycopg2",
    "psycopg2-binary": "+psycopg2",
    "pymysql": "+pymysql",
    "mysqlclient": "+mysqldb",
    "mysql-connector-python": "+mysqlconnector",
}

_SCRIPT = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")
SOURCE_SUFFIXES = (".py", *_SCRIPT, ".rs", ".css")
_RUN_FILE_RE = re.compile(
    r"(?:^|/)(?:Makefile|justfile|Procfile|Dockerfile[^/]*|tox\.ini|noxfile\.py|package\.json"
    r"|[^/]+\.sh|(?:docker-)?compose[^/]*\.ya?ml)$|^\.github/workflows/[^/]+\.ya?ml$"
)
_PYTHON_IMPORT_RE = re.compile(r"\b(?:import|import_module)\b")
_JS_IMPORT_RE = re.compile(
    r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)["']([^"'\s]+)["']"""
)
_CSS_IMPORT_RE = re.compile(r"""@(?:import|plugin|tailwind)\s+["']?([\w@/-]+)""")
#: A comment, or a workflow step's name, which says and does not run.
_LABEL_RE = re.compile(r"\s*(?:#|-?\s*name\s*:)")
_RUST_USE_RE = re.compile(r"\b([a-z][a-z0-9_]*)::")


@dataclass(frozen=True)
class Use:
    """Where a package is used. Never the line itself, which can hold a password."""

    package: str
    path: str
    line: int | None


def is_source_path(path: str) -> bool:
    return is_project_path(path) and path.lower().endswith(SOURCE_SUFFIXES)


def is_run_path(path: str) -> bool:
    return is_project_path(path) and _RUN_FILE_RE.search(path) is not None


def is_use_path(path: str) -> bool:
    """Whether a file can show a use: code, or a file that runs a tool."""
    return is_source_path(path) or is_run_path(path)


def _python_modules(text: str) -> dict[str, int]:
    """Every dotted name a Python file imports, and its line."""
    if not _PYTHON_IMPORT_RE.search(text):
        return {}
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return {}
    found: dict[str, int] = {}
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
        elif isinstance(node, ast.Call) and node.args:
            called = node.func.attr if isinstance(node.func, ast.Attribute) else ""
            called = node.func.id if isinstance(node.func, ast.Name) else called
            first = node.args[0]
            if called in {"import_module", "importorskip", "__import__"} and isinstance(
                first, ast.Constant
            ):
                names = [str(first.value)]
        for name in names:
            found.setdefault(name, getattr(node, "lineno", 1))
    return found


def _modules(package: str) -> tuple[str, ...]:
    return MODULES.get(package, (package.replace("-", "_"),))


def _imported(package: str, names: Mapping[str, int]) -> int | None:
    """The line that imports `package`, by its module or anything under it."""
    for module in _modules(package):
        for name, line in names.items():
            if name.lower() == module.lower() or name.lower().startswith(f"{module.lower()}."):
                return line
    return None


def _line_of(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1


def _script_packages(text: str) -> dict[str, int]:
    """Every package a JavaScript or TypeScript file loads, and its line."""
    found: dict[str, int] = {}
    for match in _JS_IMPORT_RE.finditer(text):
        row = text[text.rfind("\n", 0, match.start()) + 1 : match.start()].lstrip()
        if row.startswith(("//", "*", "/*")):
            continue
        parts = match[1].split("/")
        name = "/".join(parts[:2]) if match[1].startswith("@") else parts[0]
        found.setdefault(name.lower(), _line_of(text, match.start()))
    return found


def _in_source(path: str, text: str, wanted: Iterable[str]) -> dict[str, int]:
    lowered = path.lower()
    found: dict[str, int] = {}
    if lowered.endswith(".py"):
        names = _python_modules(text)
        for package in wanted:
            if (line := _imported(package, names)) is not None:
                found[package] = line
            elif (url := DRIVER_URLS.get(package)) and url in text:
                found[package] = _line_of(text, text.index(url))
        return found
    if lowered.endswith(".rs"):
        crates = {match[1]: match.start() for match in _RUST_USE_RE.finditer(text)}
        return {
            package: _line_of(text, crates[package.replace("-", "_")])
            for package in wanted
            if package.replace("-", "_") in crates
        }
    if lowered.endswith(".css"):
        loaded = {m[1].lower(): _line_of(text, m.start()) for m in _CSS_IMPORT_RE.finditer(text)}
        if "tailwindcss" in wanted and loaded.keys() & {"tailwindcss", "base", "utilities"}:
            return {"tailwindcss": min(loaded.values())}
        return {}
    loaded = _script_packages(text)
    return {package: loaded[package] for package in wanted if package in loaded}


def _run_by(path: str, text: str, wanted: Iterable[str]) -> dict[str, int]:
    """Tools a script, workflow or container file runs by name."""
    found: dict[str, int] = {}
    for package in wanted:
        for command in RUN_TOOLS.get(package, ()):
            # A command, so not the name in `"vite": "^5"` or `vite.config`.
            pattern = re.compile(rf"(?<![\w./@-]){re.escape(command)}(?![\w./@-]|\"\s*:)")
            for position, row in enumerate(text.splitlines(), 1):
                if _LABEL_RE.match(row) or not pattern.search(row):
                    continue
                found[package] = position
                break
            if package in found:
                break
    return found


def configured(paths: Iterable[str], declared: Iterable[str]) -> list[Use]:
    """Declared tools whose own config file is in the repository."""
    names = [(path, path.rsplit("/", 1)[-1]) for path in sorted(paths) if is_project_path(path)]
    found: list[Use] = []
    for package in sorted(set(declared) & CONFIG_FILES.keys()):
        starts = CONFIG_FILES[package]
        path = next((path for path, name in names if name.startswith(starts)), None)
        if path is not None:
            found.append(Use(package, path, None))
    return found


def uses_in(path: str, text: str, declared: Iterable[str]) -> list[Use]:
    """The declared packages `path` uses, by import, command or connection URL."""
    wanted = sorted({package for package in declared if package in TECHNOLOGY_NAMES})
    found: dict[str, int] = {}
    if is_source_path(path):
        found |= _in_source(path, text, wanted)
    if is_run_path(path):
        ran = _run_by(path, text, wanted)
        found |= {package: line for package, line in ran.items() if package not in found}
    return [Use(package, path, line) for package, line in sorted(found.items())]


__all__ = ["Use", "configured", "is_use_path", "uses_in"]
