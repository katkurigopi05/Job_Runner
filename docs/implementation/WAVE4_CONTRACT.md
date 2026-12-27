# Wave 4 contract: coding workspace and system-design whiteboard

Draft for owner approval, 2026-12-21. Owner's decisions the same day:
the code runner has **both** a Docker runner and a local runner, and the
lead picks the libraries (CodeMirror 6 for the editor, Excalidraw for the
whiteboard). Practice history is text only (owner, 2026-12-15): code,
results and scenes, never audio or video.

## A. Code runner (backend)

`packages/interview/coding/runner.py`, behind one `CodeRunner` protocol:
`run(language, code, stdin, tests) -> RunResult`.

- **Languages:** `python` and `javascript` only. Both exist on this Mac
  (`python3`, `node`) and as small Docker images. Anything else is
  `invalid_request`.
- **`docker` runner (the default):** `docker run --rm --network none
  --read-only --tmpfs /tmp:rw,size=64m --memory 256m --memory-swap 256m
  --cpus 1 --pids-limit 64 --cap-drop ALL --security-opt no-new-privileges
  --user 65534:65534 --pull never --log-driver none`, with the code passed on stdin, never mounted from the
  repo. Images `python:3.12-slim` and `node:22-alpine`, pinned by digest in
  one constant; `make coding-images` pulls them, and the runner never pulls
  one itself. On a missing image or a stopped Docker, it answers
  `runner_unavailable` with that reason.
- **`local` runner:** a subprocess in a fresh temporary directory, with an
  empty environment except `PATH`. Python runs as `python3 -I -S`. Limits are
  set through `resource.setrlimit` (CPU seconds, open files, file size), and
  on macOS it runs under `sandbox-exec` with a profile that denies network
  access, writes outside its temporary directory, signals to other processes,
  and fork. It **denies reads by default**: only the runtime's executable,
  standard library and the dylibs it loads (under the system or the runtime's
  own prefix) and its temporary directory are readable; ancestor folders can be
  stat'ed but not listed, except `/`, which macOS needs to start any process
  (review 194, 2026-12-22). Memory is capped at 256 MiB and the temporary
  directory at 64 MiB by **sampling every 50 ms**: these are not hard limits,
  and a run can overshoot between samples. A breach, or a sample that cannot be
  taken, kills the process group; a breach found by the final scan after exit
  still fails the run ("Disk limit exceeded"). Docker's limits are hard. Code
  goes in on stdin or a file in that directory, never as a process argument
  (review 142, 2026-12-21). The page says plainly that this runner runs the
  code as you, on this Mac, and that its limits are sampled.
- **Choosing the runner:** `CODING_RUNNER=docker|local`, shipped as
  `docker`, and the page can override it for one run. **There is no fallback
  either way:** if Docker is down, the run fails and says so; it never moves
  to `local` on its own.
- **Limits for both runners:** 10 s of wall time (the process or container
  is killed, and `timed_out` is set), stdout and stderr capped at 64 KiB each
  (the cut is marked), source code capped at 64 KiB, and one run at a time
  (`asyncio.Semaphore(1)`), so the Mac stays responsive.
- **Tests:** a problem's tests run inside the same sandbox, through a small
  harness per language that prints JSON results. The harness never imports
  anything from the repo.
- **Logging:** structlog records the language, runner, time and exit code,
  never the code or its output.

## B. API and storage

- `apps/api/routers/interview_coding.py`, under the existing localhost
  guard:
  - `POST /interview/coding/run` accepts `{language, code, stdin?,
    problem_id?, runner?}` and returns `{stdout, stderr, exit_code,
    timed_out, truncated, runner, duration_ms, tests?: [{name, passed,
    message}]}`.
  - `GET /interview/coding/problems` and `GET /interview/coding/problems/{id}`
    return the visible test cases only.
  - `GET /interview/coding/runners` reports whether each runner is
    available, and why not.
  - Errors use the shared envelope; `runner_unavailable` is added to the
    codes.
- `POST`, `GET` and `PATCH /interview/design/sessions` save and load a
  whiteboard: its prompt, the scene as Excalidraw JSON (at most 2 MiB) and
  the owner's notes.
- **One migration with two tables:**
  - `interview_coding_attempts`: problem_id, language, code, result_json,
    runner, created_at;
  - `interview_design_sessions`: prompt, scene_json, notes, created_at,
    updated_at.

  Both hold text only.
- Pydantic models live in `packages/interview/coding/contracts.py`, which
  the lead writes first, so the parts can be built at the same time.

## C. Problem bank

`seeds/coding_problems.json` holds 154 problems: 31 easy, 102 medium and 21
hard. 150 are the problems of the NeetCode 150 list, each with its
`category` (18 in all); the other 4 have none and are shown under "More
practice". The titles are the list's. The statements, tests and solutions are
**our own** (no wording copied from LeetCode, NeetCode, HackerRank or any
book). Each problem has a statement, starter code for each language, 3
visible tests and at least 5 hidden ones. Where several answers would be
right, the statement gives a rule that leaves one.

`tests/test_coding_seeds.py` runs every reference solution on all its tests,
in Python and in JavaScript, and checks that the starter code fails them.
`tests/test_coding_seed_runners.py` puts a sample through both runners: the
first 20 problems, a linked list, a tree, a class and the longest output.
The list route sends no statement and no tests, and hidden tests never reach
the browser.

## D. Coding page (`/interview/coding`)

- CodeMirror 6 from `codemirror` plus `@codemirror/lang-python` and
  `@codemirror/lang-javascript`, wrapped in a small component of our own
  (no `@uiw` wrapper) and loaded with `next/dynamic` (`ssr: false`), so no
  other page's bundle grows.
- **Layout:** problem picker and statement, the editor, a language switch,
  the runner choice with its availability, and Run and Submit buttons.
  Submit runs the hidden tests. Output, test results and the attempt
  history appear beside the editor.
- **AI review of a solution** is an opt-in per session, using the same
  disclosure as the live interview. It uses Kaggle or the local model, and
  sends only the problem and the code. It is off by default.

## E. Whiteboard page (`/interview/system-design`)

- Excalidraw, loaded with `next/dynamic` (`ssr: false`). **Its fonts and
  assets are served locally** (`EXCALIDRAW_ASSET_PATH` pointing at a copy
  under `public/`). Collaboration, sharing, the library browser and every
  link to excalidraw.com are turned off through `UIOptions` and
  `renderTopRightUI`. A Playwright check confirms that the page makes no
  request outside 127.0.0.1.
- **Layout:** a prompt picker (10 original system-design prompts in
  `seeds/design_prompts.json`), the board, a notes panel, autosave every
  10 s while the board changes, and PNG export to Downloads (done in the
  browser, nothing uploaded).
- **AI feedback** is an opt-in per session. It sends the prompt, the
  board's text labels and how its shapes connect, plus the notes, never an
  image.

## Agents and order

1. The lead writes `contracts.py` and this file.
2. In parallel:
   - **codex-3:** A and B, the runners, API and migration. Worktree
     `/private/tmp/jr-wave4-runner`, DB `jobrunner_test_wave4a`.
   - **kaggle-1:** C, the problem and prompt banks. Worktree
     `/private/tmp/jr-qwen-1`, no DB.
   - **agy-2:** E, the whiteboard page.
   - **claude-2:** D, the coding page, against B's contract with a mocked
     API.
3. **Reviews:** claude-2 reviews A's sandbox flags and the local runner's
   profile (security). codex-3 reviews D and E.
4. **Integration:** the lead runs the full suite, the gates, web tests,
   Playwright, the migration up/down/up on a scratch DB, and a real run of
   both runners. Then one PR.

## Out of scope

Other languages, multi-file projects, installing packages inside the
sandbox, sharing a board, and any hosted runner or paid service. Code never
runs on Kaggle.
