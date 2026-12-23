"""Generate an unregistered crawler reader and its offline test scaffold."""

from __future__ import annotations

import argparse
import keyword
import re
from pathlib import Path

READER = '''"""Read the public {name} job board through the crawler's PoliteFetcher."""

from packages.crawler.extract import ExtractedPosting, PostingExtractor


class {class_name}(PostingExtractor):
    ats = "{name}"

    def board_url(self, company_slug: str) -> str:
        # TODO: Validate the site identity and build its public board URL.
        raise NotImplementedError("TODO: build the {name} board URL")

    def parse(self, body: str, company_slug: str) -> list[ExtractedPosting]:
        # TODO: Parse the recorded payload, validate the board shape and map
        # source fields, including a stable posting ID and a content hash.
        raise NotImplementedError("TODO: parse the {name} board")
'''

TEST = '''"""Replay {name}'s public board records against the shared reader contract."""

import pytest

from packages.crawler.{name} import {class_name}
from tests import test_reader_contract as contract


def _job(ref: str, title: str) -> dict:
    # TODO: Use the vendor's recorded job shape, IDs, and title field.
    raise NotImplementedError("TODO: build a recorded {name} job")


def _wrap(jobs: list[dict]) -> object:
    # TODO: Build the vendor's recorded board envelope, including its empty
    # state. For HTML, adapt Reader.read or use the web reader contract.
    raise NotImplementedError("TODO: build the {name} board response")


@pytest.mark.parametrize(
    "check",
    [
        contract.test_a_new_title_keeps_the_jobs_id,
        contract.test_two_jobs_with_one_title_keep_their_own_ids,
        contract.test_an_empty_board_has_no_jobs,
    ],
)
def test_reader_contract(check):
    check(contract.Reader({class_name}(), _job, wrap=_wrap))


def test_public_board_url():
    # TODO: Replace with a recorded public URL and its site identity.
    assert {class_name}().board_url("example-co") == "https://jobs.example.test/"
'''

SOURCE = """# {name} fixture source

- Public page URL: TODO
- Captured at (UTC): TODO
- robots.txt URL and capture time (UTC): TODO
- robots.txt status and applicable rules, including crawl delay: TODO
- Recorded files and the requests they replay: TODO
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    name = parser.parse_args().name
    if not re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*", name) or keyword.iskeyword(name):
        parser.error("name must be a lowercase Python identifier in snake_case and not a keyword")

    class_name = "".join(part.capitalize() for part in name.split("_")) + "Extractor"
    files = {
        Path(f"packages/crawler/{name}.py"): READER,
        Path(f"tests/test_{name}_reader.py"): TEST,
        Path(f"tests/fixtures/{name}/source.md"): SOURCE,
    }
    for path in files:
        if path.exists() or path.is_symlink():
            parser.exit(1, f"Refusing to overwrite {path}\n")

    created = []
    try:
        for path, template in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as output:
                created.append(path)
                output.write(template.format(name=name, class_name=class_name))
    except OSError as exc:
        for path in reversed(created):
            path.unlink()
        parser.exit(1, f"Could not create reader scaffold: {exc}\n")

    for path in files:
        print(path)
    print("Register manually in packages/crawler/extract.py (extractor_for and its registry).")
    print("For discovery, update packages/crawler/find_boards.py and packages/crawler/validate.py.")
    print("See docs/ADD_A_READER.md for the contract and discovery checks.")


if __name__ == "__main__":
    main()
