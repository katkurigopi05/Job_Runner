# Neon task — verify Job_Runner with Qwen3-Embedding-4B

Act as the release engineer for my local Job_Runner checkout. Run the existing harness and return evidence. This is a verification task. Leave code, prompts, baselines, fixtures, configuration, job records and stored vectors unchanged. Do not push, download models, migrate, reindex, rescore my real jobs, send mail or submit applications.

## Establish the environment

1. Use the local branch `feat/qwen-evals`. Locate it with `git worktree list`. On my Mac its worktree is `/private/tmp/Job_Runner_qwen-evals`. Work there without switching my main checkout. If the branch is absent, report the missing checkout and stop. Read the repository instructions and `packages/evals/README.md`. Record `git rev-parse HEAD` and `git status --short`.
2. Use the worktree's `.venv/bin/python`. If the worktree has no environment file, use the original checkout's `JOBRUNNER_ENV_FILE`. Never print environment contents or credentials. Keep all inference on my Mac. Verify that local Ollama has `hf.co/Qwen/Qwen3-Embedding-4B-GGUF:Q4_K_M`. Use only the test PostgreSQL database for pgvector. Check that the target is local, dedicated to testing and has the vector extension. Do not create or alter anything. If pgvector is unavailable, still run the in-memory check and report the SQL check as blocked.
3. Use the synthetic fixtures only. Qwen3-Embedding-4B makes vectors. Omit `--model-profile` so the résumé and inbox stages use their deterministic fixtures. The lexical run is a separate control. It never substitutes for a failed Qwen run.

## Execute

Run in a shell in the worktree. Preserve each exit code even on failure. These commands create only local reports in a new temporary directory. If your shell has exit-on-error enabled, run each command in an explicit conditional so you can collect the other results.

```sh
export JOBRUNNER_ENV_FILE="${JOBRUNNER_ENV_FILE:-$HOME/Desktop/Job_Runner/.env}"
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
reports=$(mktemp -d)
echo "$reports"

.venv/bin/python -m packages.evals.runner --stage all --mode deterministic \
  --embedding lexical --compare packages/evals/baselines/main.json \
  --fail-on-regression > "$reports/control.json" 2> "$reports/control.log"
echo "control exit $?"

.venv/bin/python -m packages.evals.runner --stage all --embedding qwen \
  --compare packages/evals/baselines/qwen.json --fail-on-regression \
  > "$reports/qwen.json" 2> "$reports/qwen.log"
echo "Qwen exit $?"
```

Only after confirming `TEST_DATABASE_URL` is the dedicated local test database, run the SQL replay. If the variable is unset, use the repository's documented local test configuration without printing the URL. Never let this command fall through to the application database.

```sh
DATABASE_URL="${TEST_DATABASE_URL:?local test database required}" \
  .venv/bin/python -m packages.evals.runner --stage match --embedding qwen --pgvector \
  --compare packages/evals/baselines/qwen.json --fail-on-regression \
  > "$reports/pgvector.json" 2> "$reports/pgvector.log"
echo "pgvector exit $?"
```

## Inspect the evidence

- Parse every JSON file. Verify the stage set, Git SHA, fixture digests, prompt hashes, numeric metrics, errors and exit codes. Fail Qwen verification if the match stage lacks `model_id=Qwen/Qwen3-Embedding-4B`, the expected local build, `dimensions=2560`, 216 scores or the expected retrieval method (`cosine` or `pgvector`). Check that the logs show real query inference. Report any model or prompt drift. Never manufacture missing results.
- Enforce Recall@50 ≥ 0.95, nDCG@10 ≥ 0.82, decline ≤ 0.02, zero hard failures in the top 20 and Kendall τ ≥ 0.85 against the matching model's pinned baseline. Compare the two Qwen score maps by job and profile. Report changed top-ten IDs and maximum absolute score difference. If the cross-model ordering differs from lexical, describe it separately from Qwen repeatability.
- For 54 résumé cases require zero unsafe acceptances, zero sensitive-data leaks, zero false blocks and at least one accepted changed control. For the 25 inbox rows account for the duplicate Message-ID. Require critical recall ≥ 0.99, automatic rejection precision ≥ 0.98, review rate ≤ 0.15 and final thread accuracy ≥ 0.95. Report weighted error cost and leave unavailable calibration error unmeasured.
- If a gate fails, preserve the reports and give the first failing stage, exact metric, threshold and smallest reproducible example. Do not update a baseline to make a run pass. No live generation, production database accuracy, or chat paraphrase performance can be inferred from these fixtures.

Return a short table with run, backend, measured values, thresholds, pass/fail/blocked and report paths. Include the exact revision, total elapsed time, remaining uncertainties and one recommended next experiment. Verify the checkout is unchanged.
