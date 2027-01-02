"""`make latex`: TinyTeX, the packages the PDF styles use, and one build of each.

TinyTeX's own installer deletes the folder it installs into, so it is only run
when this machine has no LaTeX and no TinyTeX folder. Packages already there
are left alone.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from packages.core.enums import LatexLook
from packages.tailor.latex_build import LatexFailed, build_letter, find_engine
from packages.tailor.parse import Contact

INSTALLER = "https://tinytex.yihui.org/install-bin-unix.sh"
TINYTEX_FOLDERS = ("Library/TinyTeX", ".TinyTeX")
DOWNLOAD_TIMEOUT_S = 60
#: What `latex_export.py` and `latex_cv.py` load that TinyTeX may lack. `tlmgr`
#: brings what these need in turn, where the package says so: fontawesome6 loads
#: luatexbase without naming it. The CI job `latex` starts from a fresh TinyTeX.
PACKAGES = (
    "academicons",
    "colortbl",
    "ctablestack",
    "fancyhdr",
    "fontawesome5",
    "fontawesome6",
    "geometry",
    "hyperref",
    "iftex",
    "l3packages",
    "lm",
    "luatexbase",
    "microtype",
    "moderncv",
    "multirow",
    "pgf",
    "titlesec",
    "xcolor",
)


def install_tinytex() -> None:
    for folder in TINYTEX_FOLDERS:
        if (Path.home() / folder).exists():
            sys.exit(
                f"~/{folder} exists but has no working lualatex. Look at it and move it away, "
                "then run this again: TinyTeX's installer would delete it."
            )
    print(f"installing TinyTeX from {INSTALLER}")
    with tempfile.TemporaryDirectory() as folder:
        script = Path(folder) / "install.sh"
        with urllib.request.urlopen(INSTALLER, timeout=DOWNLOAD_TIMEOUT_S) as answer:  # noqa: S310
            script.write_bytes(answer.read())
        subprocess.run(["sh", str(script)], check=True)


def install_packages(engine: Path) -> None:
    print("adding packages (ones already there are skipped)")
    subprocess.run([str(engine.parent / "tlmgr"), "install", *PACKAGES], check=True)


def check_every_look() -> None:
    """A page in each look, so a missing package is found now and not by a résumé."""
    contact = Contact(name="Jane Doe", email="jane@example.com")
    for look in LatexLook:
        build_letter("Dear team,\n\nThis is a test page.\n\nJane Doe", contact, look)
        print(f"  {look}: ok")


def main() -> None:
    if find_engine() is None:
        install_tinytex()
    engine = find_engine()
    if engine is None:
        sys.exit("TinyTeX was installed but lualatex was not found.")
    try:
        check_every_look()
    except LatexFailed:
        install_packages(engine)
        check_every_look()
    print("LaTeX is ready. Pick a PDF style on the Résumés page.")


if __name__ == "__main__":
    main()
