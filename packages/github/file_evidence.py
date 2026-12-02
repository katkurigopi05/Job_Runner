"""What a repository's own work files show it was built with.

Added 2026-12-01 at the owner's asking, with CLAUDE.md §2.1 amended the same
day. Coursework lives in R scripts, Excel models and notebooks, and none of
those is a dependency file: a repository of them read as using nothing, so a
semester of forecasting in R and linear programming in Excel Solver backed
nothing on the résumé.

Three readers, each narrow for the reason `manifests.py` gives for its own:

- **A source file names its language by extension.** `.R` is R and `.sh` is
  Bash. Only extensions in `LANGUAGE_BY_EXTENSION`, only files in the project
  itself (`manifests.is_project_path`), and never a tool's own config file
  (`vite.config.js` is Vite's, not a JavaScript project). The tree listing is
  enough: no file is downloaded.
- **A workbook with a model in it is Excel.** Solver keeps its model as
  `solver_*` defined names, and a worked model has formulas. A workbook with
  neither is a dataset someone handed out, not Excel work, and backs nothing.
- **A notebook's imports and kernel.** `import x` and `from x import y` in its
  code cells, named through `manifests.TECHNOLOGY_NAMES` exactly as a
  requirements line is, and an R kernel is R. This reverses `manifests.py`'s
  "not imports" for notebooks only, by the owner's decision: a notebook-only
  repository otherwise declares nothing at all.

Nothing here reads a README or prose, and nothing turns an unknown package,
extension or kernel into a name by rule.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from collections.abc import Iterable

from packages.github.manifests import is_project_path, technologies

#: A file's extension to the language a résumé names. Adding a row is a
#: decision about what may appear on a résumé; make it deliberately.
LANGUAGE_BY_EXTENSION: dict[str, str] = {
    ".py": "Python",
    ".r": "R",
    ".rmd": "R",
    ".sh": "Bash",
    ".bash": "Bash",
    ".sql": "SQL",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".rs": "Rust",
    ".go": "Go",
    ".java": "Java",
    ".scala": "Scala",
    ".kt": "Kotlin",
    ".cs": "C#",
    ".cpp": "C++",
    ".cc": "C++",
    ".cxx": "C++",
    ".hpp": "C++",
    ".rb": "Ruby",
    ".php": "PHP",
    ".swift": "Swift",
    ".tf": "Terraform",
}

#: `vite.config.js`, `eslint.config.mjs`, `next.config.ts`: the tool's file.
_TOOL_CONFIG_RE = re.compile(r"\.config\.[cm]?[jt]s$", re.IGNORECASE)

_WORKBOOK_SUFFIXES = (".xlsx", ".xlsm")
_NOTEBOOK_SUFFIX = ".ipynb"

#: Fewer formulas than this is a dataset with a total row, not a model.
MIN_WORKBOOK_FORMULAS = 10
#: One part of a workbook larger than this, unpacked, is data, and is skipped.
MAX_WORKBOOK_PART_BYTES = 20_000_000

_FORMULA_RE = re.compile(rb"<f[\s>/]")
_SOLVER_RE = re.compile(rb'name="solver_')
_SHEET_RE = re.compile(r"^xl/worksheets/sheet\d+\.xml$")
#: `import a.b as c`, `from a.b import c`: the top-level module, at a line start.
_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+([A-Za-z_][\w]*)", re.MULTILINE)

#: An import name to the package `TECHNOLOGY_NAMES` knows it by, where the two
#: differ by more than `_` and `-`.
_IMPORT_PACKAGES: dict[str, str] = {
    "cv2": "opencv-python",
    "bs4": "beautifulsoup4",
}


def is_workbook_path(path: str) -> bool:
    """Whether `path` is an Excel workbook in the project itself."""
    return is_project_path(path) and path.lower().endswith(_WORKBOOK_SUFFIXES)


def is_notebook_path(path: str) -> bool:
    """Whether `path` is a Jupyter notebook in the project itself."""
    return is_project_path(path) and path.lower().endswith(_NOTEBOOK_SUFFIX)


def languages_in(paths: Iterable[str]) -> set[str]:
    """The languages the project's own source files are written in, by extension."""
    found: set[str] = set()
    for path in paths:
        name = path.rsplit("/", 1)[-1]
        if not is_project_path(path) or _TOOL_CONFIG_RE.search(name) or "." not in name:
            continue
        language = LANGUAGE_BY_EXTENSION.get("." + name.rsplit(".", 1)[-1].lower())
        if language is not None:
            found.add(language)
    return found


def workbook_technologies(data: bytes) -> set[str]:
    """`{"Excel"}` for a workbook holding a Solver model or a worked model; else nothing."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as workbook:
            solver = _solver_model(workbook)
            formulas = 0 if solver else _formula_count(workbook)
    except (zipfile.BadZipFile, KeyError, OSError, ValueError):
        return set()
    return {"Excel"} if solver or formulas >= MIN_WORKBOOK_FORMULAS else set()


def _solver_model(workbook: zipfile.ZipFile) -> bool:
    info = workbook.getinfo("xl/workbook.xml")
    if info.file_size > MAX_WORKBOOK_PART_BYTES:
        return False
    return bool(_SOLVER_RE.search(workbook.read(info)))


def _formula_count(workbook: zipfile.ZipFile) -> int:
    count = 0
    for info in workbook.infolist():
        if not _SHEET_RE.match(info.filename) or info.file_size > MAX_WORKBOOK_PART_BYTES:
            continue
        count += len(_FORMULA_RE.findall(workbook.read(info)))
        if count >= MIN_WORKBOOK_FORMULAS:
            break
    return count


def notebook_technologies(text: str) -> set[str]:
    """What a notebook's code cells import, by résumé name, and R for an R kernel."""
    try:
        notebook = json.loads(text)
    except ValueError:
        return set()
    if not isinstance(notebook, dict):
        return set()
    found = {"R"} if _kernel_language(notebook) == "r" else set()
    modules = {
        module for source in _code_sources(notebook) for module in _IMPORT_RE.findall(source)
    }
    packages = {_IMPORT_PACKAGES.get(module, module.replace("_", "-")) for module in modules}
    return found | set(technologies(packages))


def _kernel_language(notebook: dict[str, object]) -> str:
    metadata = notebook.get("metadata")
    if not isinstance(metadata, dict):
        return ""
    for key, field in (("kernelspec", "language"), ("language_info", "name")):
        section = metadata.get(key)
        if isinstance(section, dict) and isinstance(section.get(field), str):
            return str(section[field]).strip().lower()
    return ""


def _code_sources(notebook: dict[str, object]) -> list[str]:
    cells = notebook.get("cells")
    if not isinstance(cells, list):
        return []
    sources = []
    for cell in cells:
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        source = cell.get("source")
        if isinstance(source, list):
            sources.append("".join(part for part in source if isinstance(part, str)))
        elif isinstance(source, str):
            sources.append(source)
    return sources
