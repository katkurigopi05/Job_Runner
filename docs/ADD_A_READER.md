# Add a job board reader

Check the public board's `robots.txt` before capturing any page. Check the rules for
the paths you need, including listing pages, detail pages, and redirect destinations.
Use the shared `PoliteFetcher` for requests. It enforces a five-second minimum
between requests to the same host and honors a longer `Crawl-delay`. Stop if
robots forbids access or the site refuses the request. Report the refusal through
the normal crawl path.

1. From the repository root, run `make new-reader name=example`. Use a lowercase
   Python identifier in snake case. The command creates a reader, a test and a
   fixture source note. It leaves registration to you.
2. Record an allowed public listing and its empty state if available. For a paged
   board, record enough pages to show how the board signals completion. Record the
   URLs, capture times and applicable robots rules in
   `tests/fixtures/example/source.md`. Replay these records offline with a fake
   transport.
3. Implement the reader's public board URL and parsing. Use the site's posting ID,
   even when its title changes. Validate the payload before treating it as a board.
   For pagination, collect all pages, keep each ID once, propagate refusals and
   failures, and mark an incomplete read as truncated. Confirm an empty board only
   when the source provides a reliable empty state.
4. Complete the generated contract tests using the recorded payload shape. Use
   `tests/test_web_reader_contract.py` for HTML and add paged readers to
   `tests/test_paged_reader_contract.py`. Register the reader by hand in
   `packages/crawler/extract.py`. If the source supports discovery, wire up
   `packages/crawler/find_boards.py` and `packages/crawler/validate.py`.
5. Run the reader and contract tests, then lint and type-check.

```sh
.venv/bin/python -m pytest -q tests/test_example_reader.py tests/test_reader_contract.py \
  tests/test_web_reader_contract.py tests/test_paged_reader_contract.py
make lint typecheck
```
