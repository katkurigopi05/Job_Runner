.PHONY: regression worktree install rust lock up down migrate revision test lint fmt typecheck check kaggle-bridge \
        check-crawler-locations check-migrations api api-dev worker workers mcp dab grafana-setup grafana-sync grafana-up grafana-down web web-dev web-install validate-seeds discover rescore fit-topics import-portals \
        bench-matching eval-retrieval eval-paraphrased benchmark-assistant judge-pool judge-pool-write score-judgments discovery-report company-issues company-sheet deep-dive fetch-board-directories import-career-ops chunk-postings check-titles export-chunk-vectors-pending import-chunk-vectors copy-chunk-vectors query-embedder-check backfill-descriptions audit-locations prune-postings merge-duplicate-boards fold-copies export-labels export-postings import-csv inspect-csv registry-sync extract-requirements skill-links canonicalize backup backup-verify database-role private-paths crawl-metrics probe-bespoke import-mail score-mail review-resume cv load-golden validate-seeds-write wer vault-key kaggle-setup gate-0 gate-1 gate-1-live gate-2 gate-2-live gate-3 gate-4 gate-5 gate-6 \
        gate-1-only gate-2-only gate-3-only gate-4-only gate-5-only gate-6-only

PY := .venv/bin

install:
	python3.12 -m venv .venv
	$(PY)/pip install --upgrade pip
	$(PY)/pip install -e ".[dev]" -c constraints.txt

.PHONY: interview-voices
interview-voices:
	uv pip install --python $(PY)/python 'kokoro-onnx>=0.7' 'moonshine-voice>=0.1.6'
	$(PY)/python -m packages.interview.anyjob.speech

# make latex — install TinyTeX if it is missing, and the packages the LaTeX PDF
# styles use. Optional: without it every résumé is made in the standard style.
.PHONY: latex
latex:
	$(PY)/python -m scripts.install_latex

# make rust — build the Rust skill matcher into .venv (needs cargo; see
# rust/pattern-search-rs). Optional: without it `skill_vocab.find_skills` asks
# `re`, with the same answers 6x slower. Run again after changing the crate, and
# `$(PY)/pip uninstall pattern-search-rs` turns it off.
rust:
	$(PY)/pip install ./rust/pattern-search-rs

# make lock — re-resolve constraints.txt, the exact versions CI, the image and
# `make install` use. Run it when the weekly "latest dependencies" CI leg is
# green, or to take a release on purpose; commit the result, and the PR's CI
# then tests exactly what it pins. Needs uv (https://docs.astral.sh/uv/).
lock:
	uv pip compile pyproject.toml --extra dev --universal --python-version 3.12 --quiet -o constraints.txt

up:
	docker compose up -d

down:
	docker compose down

migrate:
	$(PY)/alembic upgrade head

# make revision m="add lever adapter tables"
revision:
	$(PY)/alembic revision --autogenerate -m "$(m)"

test:
	$(PY)/pytest -q

lint:
	$(PY)/ruff check .
	$(PY)/ruff format --check .

fmt:
	$(PY)/ruff format .
	$(PY)/ruff check --fix .

typecheck:
	$(PY)/mypy packages/core packages/ats packages/github packages/tailor \
		packages/crawler packages/matching packages/evals packages/inbox packages/llm packages/interview packages/career packages/export \
		apps/api apps/cli apps/worker

# Isolate gate commands that run outside pytest's conftest.
define with-test-controls
	test_controls_dir=$$(mktemp -d) || exit; \
	trap 'rm -rf "$$test_controls_dir"' EXIT; \
	JOBRUNNER_WORKER_CONTROLS_TEST_DIR="$$test_controls_dir" \
	JOBRUNNER_WORKER_CONTROLS_FILE="$$test_controls_dir/worker-controls.json" $(1)
endef

.PHONY: new-reader
new-reader: export READER_SCAFFOLD_NAME := $(value name)
new-reader:
	$(PY)/python scripts/new_reader.py -- "$${READER_SCAFFOLD_NAME}"

# Schema drift: the migrations must fully describe the models.
check-migrations:
	$(call with-test-controls,$(PY)/alembic check)

check: lint typecheck test

# `make api` never restarts itself: a restart ends a running exam or practice
# interview, and a folder iCloud syncs touches files nobody edited. Restart it by
# hand after an update. `make api-dev` restarts on every saved file, for editing.
#
# The bounded shutdown is what lets either one stop. Uvicorn waits for open
# connections, and the dashboard's live status stream never closes, so with a tab
# open a stop or a reload left the API accepting nothing. Three seconds covers an
# ordinary request.
api:
	$(PY)/uvicorn apps.api.main:app --host 127.0.0.1 --port 8000 --timeout-graceful-shutdown 3

api-dev:
	$(PY)/uvicorn apps.api.main:app --reload --host 127.0.0.1 --port 8000 --timeout-graceful-shutdown 3

kaggle-bridge:
	JOBRUNNER_ENV_FILE="$${JOBRUNNER_ENV_FILE:-$$(dirname "$$(git rev-parse --path-format=absolute --git-common-dir)")/.env}" \
		PYTHONPATH="$(CURDIR)" $(PY)/python -m packages.llm.kaggle_bridge

worker:
	$(PY)/python -m apps.worker.run

# make workers — one process, 100 independent claimants (the owner's default,
# 2026-12-22); `n=4` for fewer. The queue was always safe for this (SKIP
# LOCKED); nothing could start more than one.
# Each claimant holds a database connection for its task and takes a second
# beside it, so the pool is sized to the count; the worker refuses a count
# its pool cannot hold.
workers:
	DB_POOL_SIZE=$(shell expr 2 \* $(or $(n),100)) $(PY)/python -m apps.worker.run --workers $(or $(n),100)

# Speaks MCP over stdio; Claude Code launches it itself via .mcp.json.
# Run it by hand only to check it starts. It needs `make api` running.
web-install:
	cd apps/web && npm install

# The dashboard. Talks to the API through a Next rewrite rather than from the
# browser, so the API keeps refusing non-loopback callers and needs no CORS.
#
# Built first, then served. The development server sent 2.7 MB of scripts a page
# where this sends 0.2 MB, and compiled each page again after it sat unused.
# Run it again after pulling changes. `make web-dev` reloads as files are edited.
web:
	cd apps/web && npm run build && npm run start

web-dev:
	cd apps/web && npm run dev

mcp:
	$(PY)/python -m apps.mcp.server

# Data API Builder over companies, postings and matches: REST with $filter,
# $select, $orderby and paging, a Swagger page, and GraphQL. Read only, on
# 127.0.0.1:5050. Through the launcher and never `dab start` typed here: it
# is what decides where the tool listens, starts and connects.
# make dab                          then http://127.0.0.1:5050/swagger
# JOBRUNNER_DAB_PORT=5099 make dab
dab:
	$(PY)/python -m scripts.run_dab

# Optional read-only Grafana telemetry sidecar (`127.0.0.1:3002`, off by default).
# Provisions the `telemetry` schema (non-PII views) and least-privilege
# `jobrunner_grafana` read-only role, mirrors llm-audit/llm-timings metadata,
# and starts Grafana with three provisioned dashboards.
grafana-setup:
	$(PY)/python -m scripts.grafana_setup

grafana-sync:
	$(PY)/python -m scripts.grafana_setup --sync-only

grafana-up:
	docker compose up -d --wait postgres
	$(PY)/python -m scripts.grafana_setup
	docker compose --profile grafana up -d grafana

grafana-down:
	docker compose --profile grafana stop grafana

# Sequential live validation. A Greenhouse API 404 is checked against the
# rendered board before the slug is reported missing. Expect ~50 minutes.
tailor-batch:
	$(PY)/python -m scripts.batch_tailor

eval-tailor:
	$(PY)/python -m scripts.eval_tailor

wer:
	$(PY)/python -m scripts.wer $(if $(clips),--clips "$(clips)",)

doctor:
	$(PY)/python -m scripts.doctor

# make private-paths root=~/.local/share/jobrunner          # dry run
# make private-paths root=~/.local/share/jobrunner apply=1  # verified copy
# The source is retained. Switching JOBRUNNER_ENV_FILE and deleting the old
# copy are separate owner decisions documented in docs/PRIVATE_PATH_CUTOVER.md.
private-paths:
	@test -n "$(root)" || (echo "set root=<private-directory>" && exit 1)
	$(PY)/python -m scripts.private_paths --destination "$(root)" $(if $(filter 1,$(apply)),--apply,)

# A fresh Fernet key for VAULT_KEY. Printed, never written: .env is
# gitignored and stays that way, and appending blindly would leave two
# VAULT_KEY lines with the stale one winning on some readers.
vault-key:
	@$(PY)/python -c 'from packages.core.vault import generate_key; print(generate_key())'

# make kaggle-setup — after saving a new Kaggle session's link (Reconnect in the
# assistant), load the model chosen in the dashboard (Qwen4 35B-A3B when none
# is saved; 27B is the other choice) and its helper, and point Jobrunner at that kernel. Reuses a kernel that already has them; deletes idle kernels with
# nothing attached. fresh=1 deletes every kernel first. Prints no link or kernel id.
kaggle-setup:
	$(PY)/python -m scripts.kaggle_setup $(if $(fresh),--fresh,)

validate-seeds:
	$(PY)/python -m packages.crawler.validate seeds/companies.yaml

# Same sweep, but records every verdict in the registry: `checked` and
# `state` per entry, and dead boards moved to `retired:` with the statuses
# that condemned them rather than deleted. Needs network egress.
validate-seeds-write:
	$(PY)/python -m packages.crawler.validate seeds/companies.yaml --write

# make worktree NAME=workable BRANCH=feat/workable-adapter
#
# A worktree for a second agent, set up so `make gate-0` actually runs there.
# Three things bite otherwise, and all three did:
#
#   - no .venv, so every $(PY)/ command fails
#   - no .env, because it is gitignored and does not travel with a worktree,
#     so alembic cannot reach the database
#   - a system python that is not the project's 3.12, so `python -m playwright`
#     reports missing when it is installed
#
# The symlink and the exported path fix all three. .env itself is deliberately
# not copied: one file, one place, and a second copy is a secret waiting to be
# committed from a directory nobody is watching.
#
# The path is printed and never a line of the file. An agent runs this, and what
# it reads goes into its transcript and to a model: it used to print VAULT_KEY.
WORKTREES ?= /private/tmp

worktree:
	@test -n "$(NAME)" || (echo "set NAME=<short-name>" && exit 1)
	@test -n "$(BRANCH)" || (echo "set BRANCH=<branch-name>" && exit 1)
	git fetch origin main
	git worktree add "$(WORKTREES)/Job_Runner_$(NAME)" -b $(BRANCH) origin/main
	ln -sfn "$(CURDIR)/.venv" "$(WORKTREES)/Job_Runner_$(NAME)/.venv"
	@echo
	@echo "cd $(WORKTREES)/Job_Runner_$(NAME)"
	@file="$${JOBRUNNER_ENV_FILE:-$$(dirname "$$(git rev-parse --path-format=absolute --git-common-dir)")/.env}"; \
	if test -f "$$file"; then \
		echo "Then export this before running make gate-0:"; \
		echo "  export JOBRUNNER_ENV_FILE=\"$$file\""; \
	else \
		echo "There is no settings file at $$file. Copy .env.example there first."; \
	fi

# Gate 0 — CLAUDE.md §9. All assertions covered:
#   pytest green, POST /applications reaches submitted, invalid transition
#   raises, duplicate (candidate_id, url) returns 409, ApplicationEvent rows
#   exist for every transition, ruff + mypy clean, migrations match models.
#
# REQUIRE_DB=1 so a missing database fails the gate instead of skipping the
# tests that do most of the asserting.
# The test files each labelled gate runs. CI names these gates too, and used to
# repeat the file lists in `.github/workflows/ci.yml` — which drifted: the CI
# step called "gate-3" ran 131 tests where `make gate-3` ran 178, and "gate-5"
# ran 150 where the gate ran 243. Both still *ran* under gate-0, so nothing was
# unchecked; what was lost is the label saying which phase regressed, which is
# the exact cost §13 warns about. One definition, read by both.
GATE1_TESTS := tests/test_greenhouse.py tests/test_greenhouse_har.py \
  tests/test_lever.py tests/test_ashby.py tests/test_workable.py \
  tests/test_application_route.py tests/test_adapter_fill.py \
  tests/test_posting_readiness.py tests/test_answers_use_the_adapters_key_map.py
GATE2_TESTS := tests/test_gate2.py tests/test_worker.py tests/test_application_approval.py
GATE3_TESTS := tests/test_no_fabrication.py tests/test_cover_letter.py \
  tests/test_apply_cover_letter.py tests/test_tailor_cache.py \
  tests/test_apply_uploads_tailored.py
GATE4_TESTS := tests/test_mcp.py tests/test_mcp_tracking.py tests/test_mcp_ids.py \
  tests/test_mcp_status.py tests/test_mcp_grading.py
CRAWLER_LOCATION_TESTS := tests/test_structured_locations.py tests/test_workday_country_locations.py \
  tests/test_crawl_skips_abroad.py tests/test_crawl_search_area.py \
  tests/test_location_area.py tests/test_remote_declared.py

# The suite refuses the live database and requires the jobrunner:test mark.
check-crawler-locations:
	REQUIRE_DB=1 $(PY)/pytest -q $(CRAWLER_LOCATION_TESTS)

GATE5_TESTS := $(CRAWLER_LOCATION_TESTS) tests/test_icims_reader.py tests/test_oracle_reader.py tests/test_paylocity_reader.py tests/test_crawler.py tests/test_matching.py tests/test_jsonld.py \
  tests/test_bespoke_probe.py tests/test_labeling_loop.py \
  tests/test_crawl_status.py tests/test_crawler_spider_ui.py \
  tests/test_posting_url_is_reachable.py \
  tests/test_crawl_store.py tests/test_crawl_runs.py tests/test_crawl_dispatch.py \
  tests/test_crawl_scheduler.py tests/test_shared_ratelimit.py \
  tests/test_incremental_matching.py tests/test_scoring_backlog.py tests/test_workday.py \
  tests/test_phenom_reader.py \
  tests/test_migration_posting_dedupe.py \
  tests/test_registry_sync.py tests/test_worker_host_blocking.py \
  tests/test_matching_threshold.py tests/test_csv_to_match_e2e.py \
  tests/test_request_cost.py tests/test_request_budget.py \
  tests/test_eligibility.py tests/test_matches_api.py \
  tests/test_feed_reads_as_encouraging.py \
  tests/test_experience_requirements.py tests/test_sponsorship_filter.py \
  tests/test_hybrid_retrieval.py
GATE6_TESTS := tests/test_inbox.py tests/test_inbox_duplicates.py \
  tests/test_inbox_schedule.py \
  tests/test_imap_checkpoint.py tests/test_tracker_columns.py

gate-0: lint typecheck check-migrations
	REQUIRE_DB=1 $(PY)/pytest -q
	@echo "gate-0 passed"

# Gate 1 — CLAUDE.md §9. The offline half: the adapter drives a real Chromium
# against a local fixture of a Greenhouse form, end to end.
#
# The other half (a LIVE Greenhouse posting) cannot run here and is not
# asserted by this target. Run `make gate-1-live URL=<posting>` for that.
gate-1: gate-0
	REQUIRE_DB=1 $(PY)/pytest -q $(GATE1_TESTS)
	@echo "gate-1 (offline) passed"

# Gate 2 — CLAUDE.md §9. The offline half: the review queue carries every
# unfilled field with the employer's original wording, and approving resumes
# the run. The fill-rate half of the gate needs a real posting and a real
# profile, which is `make gate-2-live`.
gate-2: gate-0
	REQUIRE_DB=1 $(PY)/pytest -q $(GATE2_TESTS)
	@echo "gate-2 (offline) passed"

# make gate-2-live URL=https://job-boards.greenhouse.io/<company>/jobs/<id>
#
# The half that cannot be faked: fills a real form from the real profile and
# reports what fraction of fields it answered with no manual input. §9 asks for
# >=80%.
gate-2-live:
	@test -n "$(URL)" || (echo "set URL=<greenhouse posting url>" && exit 1)
	$(call with-test-controls,$(PY)/python -m scripts.live_check "$(URL)")

# Gate 3 — CLAUDE.md §9 Phase 3. The fabrication merge gate: 20 job descriptions
# crossed with 3 resumes, plus the two deliverables the gate's own wording asks
# for and never checked. The cover letter and the per-company tailoring cache
# were both built, both tested, and neither ran here — so "gate-3 passes" meant
# less than "Phase 3 works", which is exactly the gap CLAUDE.md §15 exists to
# stop. test_apply_uploads_tailored is in for the same reason: it asserts the
# tailored file is the one that reaches the employer, which is the defect that
# survived a green Gate 3 for as long as nothing checked it.
#
# The fabrication half is unchanged: 20 job descriptions crossed with 3
# résumés, plus adversarial cases the guard must reject and legitimate
# rewrites it must allow, plus the tailored-PDF round trip.
gate-3: gate-0
	REQUIRE_DB=1 $(PY)/pytest -q $(GATE3_TESTS)
	@echo "gate-3 passed"

# Gate 5 — CLAUDE.md §9. A full cycle inside the rate limit, a second run
# emitting zero postings, and hand-labeled postings ranking sanely.
#
# The JSON-LD suites are in for the reason the tailored-résumé one is in
# gate-3: they assert wiring the module's own tests cannot see — that the
# crawler reaches a bespoke page at all, and that validation does not condemn
# every live one.
#
# test_labeling_loop is in because this gate's second half is about label
# quality, and the loop that produces owner-graded labels can fail in a way no
# count reveals: a corpus drawn only from the ranker's own shortlist carries
# the sampling bias `provenance: owner` is supposed to mean it escaped.
gate-5: gate-0
	REQUIRE_DB=1 $(PY)/pytest -q $(GATE5_TESTS)
	@echo "gate-5 passed"

# Gate 4 — CLAUDE.md §9. A full apply-to-review cycle driven by tool calls
# alone, plus the tool surface's own invariants.
gate-4: gate-0
	REQUIRE_DB=1 $(PY)/pytest -q $(GATE4_TESTS)
	@echo "gate-4 passed"

# Gate 6 — CLAUDE.md §9. Alias routing to the right application, and
# classification accuracy on 30 hand-labeled recruiter emails.
gate-6: gate-0
	REQUIRE_DB=1 $(PY)/pytest -q $(GATE6_TESTS)
	@echo "gate-6 passed"

# The labelled subsets on their own, without re-running gate-0. CI runs gate-0
# once and then these for the label; a developer wants `make gate-N`, which
# keeps the gate-0 dependency so a gate cannot pass on a red suite.
gate-1-only:
	REQUIRE_DB=1 $(PY)/pytest -q $(GATE1_TESTS)
gate-2-only:
	REQUIRE_DB=1 $(PY)/pytest -q $(GATE2_TESTS)
gate-3-only:
	REQUIRE_DB=1 $(PY)/pytest -q $(GATE3_TESTS)
gate-4-only:
	REQUIRE_DB=1 $(PY)/pytest -q $(GATE4_TESTS)
gate-5-only:
	REQUIRE_DB=1 $(PY)/pytest -q $(GATE5_TESTS)
gate-6-only:
	REQUIRE_DB=1 $(PY)/pytest -q $(GATE6_TESTS)

# Everything CI checks, in one command (wave 6 D): gates 0-6, migrations up,
# down and up, then the dashboard's unit tests, lint, types, build and browser
# tests on the production build. The migration check needs its own database:
# the suite must not run on one alembic has migrated (its tables and the
# test fixtures' clash), so the two URLs must differ.
#   make regression TEST_DATABASE_URL=<db A> MIGRATION_DATABASE_URL=<db B>
regression:
	@test -n "$(TEST_DATABASE_URL)" || (echo "set TEST_DATABASE_URL=<a jobrunner:test database>" && exit 1)
	@test -n "$(MIGRATION_DATABASE_URL)" || (echo "set MIGRATION_DATABASE_URL=<another, empty jobrunner:test database>" && exit 1)
	@test "$(TEST_DATABASE_URL)" != "$(MIGRATION_DATABASE_URL)" || (echo "the two database URLs must differ" && exit 1)
	$(MAKE) gate-0
	@for n in 1 2 3 4 5 6; do $(MAKE) gate-$$n-only || exit 1; done
	DATABASE_URL=$(MIGRATION_DATABASE_URL) $(PY)/alembic upgrade head
	DATABASE_URL=$(MIGRATION_DATABASE_URL) $(PY)/alembic downgrade -1
	DATABASE_URL=$(MIGRATION_DATABASE_URL) $(PY)/alembic upgrade head
	cd apps/web && npm test && npm run lint && npm run typecheck && npm run build
	cd apps/web && E2E_MODE=start npm run test:e2e
	@echo "regression passed: gates 0-6, migrations, dashboard"

# make gate-1-live URL=https://boards.greenhouse.io/<company>/jobs/<id>
gate-1-live:
	@test -n "$(URL)" || (echo "set URL=<greenhouse posting url>" && exit 1)
	$(call with-test-controls,$(PY)/python -m scripts.live_check "$(URL)")

# make discover — one aggregator sweep, then promote what resolved into
# seeds/companies.yaml. Broad and slow; the crawl is narrow and fast.
discover:
	$(PY)/python -m scripts.discover

# make crawl — poll the company registry for new postings.
#
# Enqueues; `make worker` does the work. `apps/worker/crawl_job.py` has been
# wired into the worker since Phase 5 and nothing ever enqueued it, so the
# registry was polled only when someone inserted a row by hand — which is why
# postings went stale with nothing looking broken.
#
#     make crawl                        one cycle over the curated seed registry
#     make crawl force=1                re-emit unchanged postings (rarely wanted)
#     make crawl dispatch=1             sweep the companies *table* instead: one
#                                       task per company, discovery for those
#                                       with no verified board yet. This is the
#                                       only path that reaches an imported CSV.
#     make crawl dispatch=1 limit=20 once=1
#                                       a bounded sweep that does not re-arm
#                                       itself — what a pilot wants.
#     make crawl dispatch=1 limit=4000 max_backlog=4000
#                                       queue a whole imported sheet in one
#                                       tick, rather than 2,000 then waiting.
#
# The default is the seed-file cycle, unchanged. `dispatch=1` is opt-in because
# it polls a candidate table that can hold thousands of rows, and a command
# whose cost changes silently is worse than one more flag.
crawl:
	$(PY)/python -m scripts.crawl $(if $(force),--force,) $(if $(filter 1,$(dispatch)),--dispatch,) $(if $(limit),--limit $(limit),) $(if $(filter 1,$(once)),--once,) $(if $(max_backlog),--max-backlog $(max_backlog),)

# make rescore — re-score every open posting against the profiles as they are
# now. Crawling already re-scores, but returns early when the sweep emitted
# nothing, so a résumé change on its own never reaches the feed without this.
#   make rescore p=backend   one profile
#   make rescore dry=1       report the change, write nothing
#   make rescore re=1        re-encode every posting first — required after an
#                            EMBEDDING_BACKEND change, since stored vectors are
#                            otherwise reused and the two are not comparable
# Rank the scorer variants against seeds/labeled_matches.yaml. Prints the
# §47 experiment rows and a verdict that is usually "not established" — see
# docs/ML_EVALUATION.md for why that is the harness working.
# make review-resume r=path/to/resume.pdf j=path/to/jd.txt
# Scores a résumé against a posting and reports what to fix, from the
# deterministic scorers rather than a model's opinion.
# make load-golden — put the twelve crawled fixture postings into the database,
# so /matches, scoring and the review screen have real job-description prose to
# work on where the crawler cannot reach a board.
load-golden:
	$(PY)/python -m scripts.load_golden

# make cv [posting=<id>] [run=1] [provider=NAME] [resume=<version>] — the
# academic CV: the base résumé, CV_DETAILS_PATH and every repository. With a
# posting it is ordered for it; run=1 rewrites its bullets under the guard.
# Stored under storage/cv/ and attached to nothing.
cv:
	$(PY)/python -m scripts.make_cv $(posting) $(if $(filter 1,$(run)),--run,) $(if $(provider),--provider $(provider),) $(if $(resume),--resume $(resume),)

review-resume:
	@test -n "$(r)" || (echo "set r=<résumé path>" && exit 1)
	$(PY)/python -m scripts.review_resume --resume "$(r)" $(if $(j),--posting-file "$(j)",) $(if $(g),--golden "$(g)",)

bench-matching:
	$(PY)/python -m scripts.bench_matching $(ARGS)

# make eval-retrieval — where each benchmark question's own posting lands in
# the assistant's search: first, in the five shown, in the list. Read-only, and
# no model is asked. The questions are in seeds/retrieval_questions.json; a
# posting that has closed is counted as gone and never as a miss. `set=heldout`
# for the half no rule was chosen on. See packages/matching/known_target.py for
# what the numbers do not say.
eval-retrieval:
	$(PY)/python -m scripts.eval_retrieval $(if $(set),--set $(set),) $(if $(out),--json $(out),)

# make eval-paraphrased — the 500 paraphrased questions in
# docs/evaluations/paraphrased_questions_500.md through the real search: where
# each question's own posting lands, overall, by family and for the 15 trap
# wordings. Read-only. `mode=qwen_semantic` (or any mode of the graded set);
# `limit=20` for a quick run; `out=file.json` keeps every outcome.
eval-paraphrased:
	$(PY)/python -m scripts.eval_paraphrased --mode $(or $(mode),shipped) $(if $(limit),--limit $(limit),) $(if $(out),--json $(out),)

# make benchmark-assistant out=<file.jsonl> — ask the assistant the 500 questions in
# docs/evaluations/assistant_benchmark_500.md (easy, medium, tough, not available,
# non-database) and score them by rules read against the database on the day.
# provider=kaggle by default; model=<id> stops the run if another model answers;
# types=easy,tough and limit=N ask fewer. A rerun with the same out= resumes.
benchmark-assistant:
	$(PY)/python -m scripts.run_assistant_benchmark --out $(out) --provider $(or $(provider),kaggle) $(if $(model),--expect-model "$(model)",) $(if $(types),--types $(types),) $(if $(limit),--limit $(limit),)

# make judge-pool — the postings to grade for the assistant's search
# (Phase 5 part 2). Asks every question in seeds/chat_judgment_questions.json
# in every search mode and prints what would be pooled; writes nothing.
# judge-pool-write adds it to retrieval_judgments for /label/questions, and
# never touches a grade already given. See packages/matching/judged.py.
judge-pool:
	$(PY)/python -m scripts.judge_pool

judge-pool-write:
	$(PY)/python -m scripts.judge_pool --write

# make score-judgments — the search against the owner's grades, per mode,
# dev questions only (the held-out half is read once, in part 3).
#   make score-judgments              once every pooled posting is graded
#   make score-judgments p=1          provisional numbers while grading goes on
#   make score-judgments freeze=1     write the baseline to storage/evaluation/
score-judgments:
	$(PY)/python -m scripts.score_judgments $(if $(p),--provisional,) $(if $(freeze),--freeze,)

# make discovery-report — every company discovery could not verify, the
# careers page found on its site, and the fix it needs (a reader for its job
# system, a careers URL on the sheet, or nothing: blocked or not hiring).
# Read-only. Writes storage/exports/discovery_failures.csv.
discovery-report:
	$(PY)/python -m scripts.discovery_report $(if $(out),--out $(out),)

# make company-issues — the companies a worker could not read and moved past
# (waiting for the deep dive), and the error list the deep dive left: each
# company it could not fix, what it found, and what to do. Read-only. Writes
# storage/exports/companies_noted.csv and storage/exports/company_errors.csv.
company-issues:
	$(PY)/python -m scripts.company_issues $(if $(dir),--dir $(dir),)

# make company-sheet — rebuild the company workbook beside the CSV: every
# company, and the ones not on a job board we read with the careers pages and
# findings discovery and the deep dive recorded. Read-only; the CSV is kept.
#   make company-sheet                         # bay_area_tech_companies.csv
#   make company-sheet src=other.csv out=x.xlsx
company-sheet:
	$(PY)/python -m scripts.company_sheet $(or $(src),bay_area_tech_companies.csv) $(if $(out),--out $(out),)

# make deep-dive — start the deep dive into the noted companies. Only with
# your permission: nothing else starts it unless DEEP_DIVE_AUTO=true.
#   make deep-dive dry=1     # how many are waiting, start none
#   make deep-dive n=50      # the 50 noted longest ago
deep-dive:
	$(PY)/python -m scripts.start_deep_dives $(if $(n),--limit $(n),) $(if $(dry),--dry-run,)

# Export the owner's swipe decisions as a labeled set. Gate 5 asks whether the
# ranker works on this owner's material and every label in the repo is a
# fixture; /swipe has been recording real judgements all along and nothing
# read them back out. See packages/matching/feedback.py for what a binary,
# feed-ordered label does and does not license.
export-labels:
	$(PY)/python -m scripts.export_labels $(if $(p),--profile $(p),) $(if $(out),--out $(out),) $(if $(kind),--kind $(kind),)

# make export-postings — every posting, open and closed, to one CSV: company,
# job type, title, URL, dates, a deadline read from the text, whether it has
# expired, the description, and a local Qwen3-Embedding-4B embedding.
#
#     make export-postings                      storage/exports/postings_with_embeddings.csv
#     make export-postings out=somewhere.csv
#
# `expired` is only as current as the last crawl — `last_seen_on_board` says
# how old — so run `make crawl` first when that matters. Needs the embeddings
# extra; the first run encodes ~80 postings a second, later runs only what
# changed. See scripts/export_postings.py for why the vectors are re-encoded
# rather than copied out of pgvector.
export-postings:
	$(PY)/python -m scripts.export_postings $(if $(out),--out $(out),)

# Gate 6 asks for 30 hand-labeled *real* recruiter emails; inbound_messages is
# 0 and the fixtures were written beside the patterns that read them. Export
# your recruiter mail, label it, and score against it.
# Sort a CSV of companies + careers URLs into what we can crawl today. Offline,
# so 3,000 rows take seconds. The bespoke remainder is written out as the work
# queue for a generic extractor rather than counted and dropped.
#
# Three different writes, deliberately separate:
#   make import-csv src=...              report only, touches nothing
#   make import-csv src=... register=1   every row into the companies table,
#                                        so discovery and dispatch can reach
#                                        them. Idempotent; a board discovery
#                                        has already verified is not downgraded.
#   make import-csv src=... write=1      append the board-shaped rows to the
#                                        curated YAML registry
# `register` is the one that makes a sheet reachable by the crawler; `write` is
# the one that edits a git-tracked file. See packages/crawler/registry.py on
# which store owns which status.
import-csv:
	@test -n "$(src)" || (echo "set src=<companies.csv>" && exit 1)
	$(PY)/python -m scripts.import_companies "$(src)" $(if $(out),--out $(out),) $(if $(filter 1,$(register)),--register,) $(if $(filter 1,$(write)),--write,)

# What a sheet actually contains, before importing it. Offline, read-only, and
# reproducible: column roles, blank and duplicate rows, how each careers URL
# classifies by structure, and what read_rows/triage will do with it. Run this
# when a count in a report does not match what you expected — it recomputes
# rather than restating.
#   make inspect-csv src=companies.csv
inspect-csv:
	@test -n "$(src)" || (echo "set src=<companies.csv>" && exit 1)
	$(PY)/python -m scripts.inspect_csv "$(src)"

# Project the curated YAML registry into the companies table the dispatcher
# reads. Idempotent, cannot reactivate a retired board, and will not overwrite
# verification evidence newer than the seed file's own `checked` stamp.
#   make registry-sync
#   make registry-sync dry=1   # preview only
# Read salary, skills and education out of postings stored before extraction
# existed. Local, resumable, no network.   make extract-requirements limit=500
# Back up the database and local artifacts; verify by restoring somewhere isolated.
#   make backup [vault=1] [browser=1]      make backup-verify dir=$HOME/jobrunner-backups/jobrunner-... [keep=1]
# make fetch-board-directories — download the two public board directories
# discovery checks before reading a company's site, into storage/board_directories/
# with their attribution. Two requests; re-run to refresh.
fetch-board-directories:
	$(PY)/python -m scripts.fetch_board_directories

# make import-career-ops src=<career-ops checkout> — read career-ops' employer
# registry (CC BY 4.0, ~60,000 boards) into storage/board_directories/, where
# discovery reads it, keeping the boards on systems the crawler reads. Offline.
# register=1 also adds the boards whose company the table does not hold yet, as
# unverified candidates (a held name is never touched); `make crawl dispatch=1`
# checks each. Just the registry, without the rest of career-ops:
#   git clone --depth 1 --filter=blob:none --sparse https://github.com/career-ops-hq/career-ops
#   git -C career-ops sparse-checkout set employers
import-career-ops:
	@test -n "$(src)" || (echo "set src=<path to a career-ops checkout>" && exit 1)
	$(PY)/python -m scripts.import_career_ops "$(src)" $(if $(filter 1,$(register)),--register,)

# make chunk-postings — split every open posting into 500-character chunks
# (125-character overlap, 25%), the windows the Qwen chunk vectors are made for.
# A posting cut at another overlap is cut again, which drops its Qwen vectors.
# The matching pass after each crawl does new postings; this clears a backlog.
chunk-postings:
	$(PY)/python -m scripts.chunk_postings

# make export-chunk-vectors-pending — write out the open postings whose chunks
# have no Qwen vector yet (new since the last import), for the Colab notebook
# scripts/colab/qwen_embed_batch.ipynb (a TPU, else a GPU). Prints the next two steps. dry=1 counts
# only; out= picks the folder (default storage/colab.nosync/data).
# Only California (any mode) and US-remote postings unless all=1.
# it=1 applies title verdicts in the owner's area.
export-chunk-vectors-pending:
	$(PY)/python -m scripts.export_pending_chunks $(if $(dry),--dry-run) $(if $(all),--all) $(if $(filter 1,$(it)),--it) $(if $(out),--out $(out))

# make check-titles — queue pending titles or merge a completed review.
check-titles:
	$(PY)/python -m scripts.check_titles $(if $(decide),--decide "$(decide)")

# make import-chunk-vectors — attach Qwen3-Embedding-4B vectors made on a Colab
# TPU to the chunks they were made from. Each posting is checked against today's
# text first; one that changed is skipped and counted. dry=1 checks and counts
# only. export= and vectors= name another run (default: the 2026-11-02 run).
import-chunk-vectors:
	$(PY)/python -m scripts.import_chunk_vectors $(if $(dry),--dry-run) $(if $(all),--all) $(if $(export),--export $(export)) $(if $(vectors),--vectors $(vectors))

# make copy-chunk-vectors — give postings that repeat a description with Qwen
# vectors the same vectors, instead of embedding the text again. dry=1 counts;
# all=1 copies outside California and US-remote too. The import does this too.
copy-chunk-vectors:
	$(PY)/python -m scripts.copy_chunk_vectors $(if $(dry),--dry-run) $(if $(all),--all)

# make query-embedder-check — embed a fixed question with Qwen3-Embedding-4B
# through the local Ollama, print how long it took, and unload the model. Needs
# `ollama pull hf.co/Qwen/Qwen3-Embedding-4B-GGUF:Q4_K_M` once (2.5 GB).
query-embedder-check:
	$(PY)/python -m scripts.check_query_embedder

# make backfill-descriptions — read every missing job description on Workday,
# Rippling, Breezy, Oracle, Phenom and Paylocity boards, whose lists carry none
# (a crawl reads five a board). ats=phenom,paylocity reads only those. One request
# a minute per host, robots.txt honoured; hours on a big backlog, and stopping keeps what it read. Then embeds, scores and chunks it.
# dry=1 counts per host and stops; limit=N reads at most N pages a host;
# hosts=N reads N hosts at once (48), each still one page a minute;
# no_retry=1 leaves pages that failed before without text instead of asking again.
# pace=5,10,15,20 reads job pages at 5 s a host, stepping slower when sites
# refuse; without it the crawler's configured delay (5 to 60 s, §2.6) applies.
# area=1 reads only listings that can be in the owner's area: a California office,
# Workday's "2 Locations", or remote in the title or location.
# feed=1 reads only postings already in the feed: those that passed the filters.
# it=1 reads only listings whose title is an IT role (packages/matching/it_titles.py);
# it_include=product_program,tech_sales_consulting adds IT-adjacent groups (and
# implies it=1). The owner's run of 2026-11-09:
#   make backfill-descriptions area=1 it_include=product_program,tech_sales_consulting pace=5,10,15,20
backfill-descriptions:
	$(PY)/python -m scripts.backfill_descriptions $(if $(dry),--dry-run) $(if $(limit),--limit $(limit)) $(if $(hosts),--max-hosts $(hosts)) $(if $(no_retry),--no-retry) $(if $(pace),--pace $(pace)) $(if $(ats),--ats $(ats)) $(if $(feed),--in-feed) $(if $(area),--owner-area) $(if $(it),--it-roles) $(if $(it_include),--it-include $(it_include))

# make audit-locations — how the search area reads every open posting's
# location, read-only. Lists the places no rule recognized and the strings most
# likely to be misread, so a gap in locality.py shows instead of hiding.
audit-locations:
	$(PY)/python -m scripts.audit_locations

# One board, one company row. The owner's sheet lists a company under an old
# name and a new one; both were verified on the same board and every posting
# on it was stored twice. A repair for a database older than the index that
# now refuses that. Back up first.
#     make merge-duplicate-boards            what would change
#     make merge-duplicate-boards apply=1    merge
merge-duplicate-boards:
	$(PY)/python -m scripts.merge_duplicate_boards $(if $(filter 1,$(apply)),--apply,)

# make fold-copies — fold open postings stored more than once word for word
# (same company, title, place and description) into one row; the others are
# kept as its copies (owner, 2026-12-07; packages/crawler/copies.py). Dry run
# unless apply=1. Run `make backup` first.
fold-copies:
	$(PY)/python -m scripts.fold_posting_copies $(if $(filter 1,$(apply)),--apply,)

# make prune-postings — delete closed postings and ones posted more than
# POSTING_MAX_AGE_DAYS (30) ago, keeping any you applied to, swiped on,
# tailored a résumé for, or graded; then compact the table so searches speed
# up. A dry run unless apply=1. Run `make backup` first: a delete is final.
#
#     make prune-postings                 what would go
#     make prune-postings apply=1         delete and compact
#     make prune-postings days=0 apply=1  closed postings only
prune-postings:
	$(PY)/python -m scripts.prune_postings $(if $(days),--max-age-days $(days),) $(if $(filter 1,$(apply)),--apply,)

backup:
	$(PY)/python -m scripts.backup create $(if $(dest),--dest $(dest),) $(if $(vault),--include-vault-ciphertext,) $(if $(browser),--include-browser-profiles,)

backup-verify:
	@test -n "$(dir)" || (echo "set dir=<backup directory>" && exit 1)
	$(PY)/python -m scripts.backup verify "$(dir)" $(if $(keep),--keep,)

# Uses DATABASE_URL for the future runtime role and requires an explicitly
# exported MAINTENANCE_DATABASE_URL. Dry-run unless apply=1. `deny` is a
# whitespace-separated list of other environment databases.
database-role:
	$(PY)/python -m scripts.database_roles $(if $(filter 1,$(apply)),--apply,) $(foreach database,$(deny),--deny-database $(database))

# Group stored listings that are confidently one requisition across sources.
#   make canonicalize dry=1   # preview
canonicalize:
	$(PY)/python -m scripts.canonicalize $(if $(dry),--dry-run,)

# Read the job-health warning of the stored matches again, after its rules change.
#   make refresh-job-health           # count, write nothing
#   make refresh-job-health write=1   # store it
refresh-job-health:
	$(PY)/python -m scripts.refresh_job_health $(if $(filter 1,$(write)),--write,)

extract-requirements:
	$(PY)/python -m scripts.extract_requirements $(if $(limit),--limit $(limit),)

# make skill-links — save the skill graph: link every posting, project and base
# résumé to the vocabulary skills it requires, declares or lists
# (packages/matching/skill_links.py). Relinks only what is stale, so rerun it
# after an extractor version bump. Safe beside a running crawl.
skill-links:
	$(PY)/python -m scripts.link_skills

registry-sync:
	$(PY)/python -m scripts.registry_sync $(if $(seeds),--seeds $(seeds),) $(if $(dry),--dry-run,)

# Where the crawl's wall-clock went, per host: time inside the rate limiter
# against time in the request. Those want opposite responses — the first is
# §2.6 being obeyed and cannot be tuned, the second is the only half where a
# speed-up exists. Reads counters, fetches nothing, safe to run mid-crawl.
#   make crawl-metrics n=30
crawl-metrics:
	$(PY)/python -m scripts.crawl_metrics $(if $(n),-n $(n),)

# The other end of import-csv. Fetches each bespoke careers page once and asks
# whether it publishes schema.org JobPosting data; only the pages that answer
# become registry rows, because a page with none is a crawl cycle that parses
# nothing forever. Needs network egress, like validate-seeds.
#   make probe-bespoke n=50        sample first
#   make probe-bespoke write=1     promote the ones that publish
# `filter 1` rather than `$(if $(write),...)`: make reads any nonempty value as
# true, so `write=0` passed --write and mutated the registry. Strict, and it
# fails safe — an unrecognised value reports instead of writing, and the script
# prints "report only — pass write=1" so a typo is visible rather than silent.
probe-bespoke:
	$(PY)/python -m scripts.probe_bespoke $(if $(csv),--csv $(csv),) $(if $(n),-n $(n),) $(if $(filter 1,$(write)),--write,)

import-mail:
	@test -n "$(src)" || (echo "set src=<mbox|eml|dir>" && exit 1)
	$(PY)/python -m scripts.import_mail --src "$(src)" $(if $(out),--out $(out),)

score-mail:
	@test -n "$(ws)" || (echo "set ws=<worksheet.yaml>" && exit 1)
	$(PY)/python -m scripts.import_mail --score "$(ws)"

rescore:
	$(PY)/python -m scripts.rescore $(if $(p),--profile $(p),) $(if $(dry),--dry-run,) $(if $(re),--re-embed,)

# make fit-topics — fit LDA over the posting corpus and print the topics plus
# the entropy distribution. An analysis tool: it calibrates MAX_TOPIC_ENTROPY
# in legitimacy.py and persists nothing.
#   make fit-topics k=20 n=500
fit-topics:
	$(PY)/python -m scripts.fit_topics $(if $(k),-k $(k),) $(if $(n),-n $(n),)

# make import-portals f=../career-ops/templates/portals.example.yml
# Pulls their maintained company list into seeds/companies.yaml. Appends
# only; nothing you wrote by hand is touched. Add --dry-run to look first.
import-portals:
	@test -n "$(f)" || (echo "set f=<path to career-ops portals.yml>" && exit 1)
	$(PY)/python -m scripts.import_portals "$(f)" $(ARGS)

# The POS tagger data the fabrication guard needs. Separate from `install`
# because it is a download, not a package: pip cannot ship it. Without it the
# guard falls back to capitalization and says so on every GuardReport.
nltk-data:
	$(PY)/python -m scripts.fetch_nltk_data

# make demo — a separate, seeded demo database and the API and dashboard on it.
# Synthetic data only (demo.invalid); see README "Quickstart".
.PHONY: demo
demo:
	bash scripts/demo.sh

# make demo-story — one made-up application, start to finish, checked at each step:
# the match, the tailored documents, a reviewed send to a local form, an
# invitation, a Companion session and its deletion. It empties the database
# TEST_DATABASE_URL names, and refuses one without the jobrunner:test mark.
.PHONY: demo-story
demo-story:
	$(PY)/python -m scripts.demo_application

# make demo-question — a count asked in the real /chat page, held to plain SQL.
# Its database is a new one beside the marked test one TEST_DATABASE_URL names,
# dropped at the end. Needs `make web-install` and Chromium.
.PHONY: demo-question
demo-question:
	$(PY)/python -m scripts.demo_question

.PHONY: coding-images
coding-images:
	@images="$$(PYTHONPATH="$(CURDIR)" $(PY)/python -m packages.interview.coding.runner)" || exit; \
	for image in $$images; do docker pull "$$image" || exit; done
