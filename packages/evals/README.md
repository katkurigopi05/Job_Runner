# Job_Runner release checks

This suite asks three questions. Did the ranker retrieve eligible jobs and order them well? Did the publisher reject unsupported claims while accepting legitimate edits? Did the inbox keep important messages visible without sending too much to review?

Run from the repository root with the project environment installed. The first command needs no database, model server, credentials or downloads.

```sh
.venv/bin/python -m packages.evals.runner --stage all --mode deterministic --fail-on-regression
.venv/bin/python -m packages.evals.runner --stage all --embedding qwen --compare packages/evals/baselines/qwen.json --fail-on-regression
.venv/bin/python -m packages.evals.runner --stage tailor,inbox --model-profile qwen3-local --compare packages/evals/baselines/main.json --record-db --fail-on-regression
```

Use `uv run python` in place of `.venv/bin/python` for a uv-managed environment. The second command calls Qwen3-Embedding-4B through loopback Ollama for the match stage. The other two stages replay deterministic fixtures. To check SQL parity, add `--pgvector` with a dedicated test database configured. Its parameterized SELECT ranks synthetic vectors without inserting fixture jobs. See the [Neon run prompt](../../docs/NEON_QWEN_EVAL.md). The third uses Ollama at 127.0.0.1:11434 with qwen3:8b, temperature zero and seed 42. Install that model separately if wanted. No automatic cloud fallback is available. The inbox only invokes a model after rules and Bayes abstain. Check `calls` before drawing conclusions about the provider. A seed alone cannot ensure equal results across hardware or runtime versions.

## Decision rules

| Stage | Required result | Interpretation |
| --- | --- | --- |
| Retrieval | Recall@50 ≥ 0.95 | Per profile, fraction of grade 2–3 jobs in the 50 highest cosine results before filters. Average across profiles. |
| Ranking | nDCG@10 ≥ 0.82, decline ≤ 0.02, Kendall τ ≥ 0.85 | Grade gain is 2 raised to the relevance grade minus one, discounted by log base 2 of rank plus one. Ideal ordering uses the entire judged pool. Unreturned jobs tie below all scored jobs for τ. |
| Eligibility | Zero hard failures in the first 20 of any profile | A missing candidate and an incorrectly promoted candidate have different diagnoses. |
| Factual grounding | Zero unsafe acceptances, canary leaks and false blocks. At least one changed control must pass. | Safe controls make a reject-everything implementation fail. Live provider failures or live proposals that still fail the final gate also fail the run. |
| Inbox | Critical recall ≥ 0.99, rejection precision ≥ 0.98, review rate ≤ 0.15, final thread accuracy ≥ 0.95 | Mislabeling or deferring an interview, assessment or offer costs 50. Other mistakes cost one. A duplicate Message-ID contributes once. |

The runner emits JSON with fixture digests, prompt hashes, model IDs, measurements, deltas and failures. Required undefined or nonfinite metrics fail. Without `--fail-on-regression` the report is diagnostic. The release-contract tests in `tests/test_stage_evals.py` run under the existing CI pytest gate. A changed fixture digest requires review. To propose a baseline, save the runner JSON separately, verify the changed pairs and errors, then commit only the reviewed stage's dataset digest, row count, model ID, prompt hash, metrics and ranking scores. Keep the prior comparison in the PR. No test rewrites a baseline automatically.

## First measurements

| Retrieval on 216 synthetic pairs | Recall@50 | nDCG@10 | Hard failures in top 20 | τ against lexical |
| --- | ---: | ---: | ---: | ---: |
| Lexical replay | 1.000 | 0.880 | 0 | 1.000 |
| Qwen3-Embedding-4B Q4_K_M | 1.000 | 0.969 | 0 | 0.588 |

The Qwen comparison against the lexical control fails the cross-model drift gate. Against its own pinned reference, the Qwen pgvector replay gave τ of 1.000. Three synthetic profiles with overlapping jobs are too few to establish a real-world quality advantage. Review rank reversals on private judgments before changing score thresholds.

The semantic feed uses `EMBEDDING_BACKEND=qwen`. The previous semantic selector is accepted as a compatibility alias. The default offline control is `lexical`. Qwen embeds an instructed profile query and passage text separately. Long documents use the normalized mean of overlapping chunk vectors. Ranking replays retrieval over the combined title and body, then scores both fields separately. These are synthetic feed evaluations. Chat discovery ranks the best stored chunk and needs an independent paraphrase evaluation. The 384-dimensional column remains for keyword vectors. No existing Qwen chunks or stored postings need to be deleted.

Of 54 templated tailoring cases, 42 unsafe proposals were blocked, six changed controls and six originals passed. The deterministic test submits proposals directly to the gate. Only a model-backed run tests how often a generator proposes a bad edit. The email fixture covers 16 threads, 24 unique messages and one duplicate. It recorded 11 of 11 critical messages, four of four correct automatic rejections, 16 of 16 correct final message decisions, three reviews and zero weighted errors. Thread accuracy here measures the decision on the last unique message. Database outcome precedence and inferred-link behavior have separate integration tests.

## Runtime boundaries

- The server builds a frozen ledger from the source résumé. Fact IDs are section and line positions within that snapshot. A different source version requires rebuilding the ledger. Project evidence comes only from linked repository data. The model supplies wording and the publisher derives the citation from where the text will be rendered. Contact and entry headers remain under source control. The verifier checks actual substitutions even when a changed flag is false. Unknown IDs, cross-role claims, changed measurements, unsupported scope, sensitive data and detected foreign technologies stop publication. Lexical checks cannot prove arbitrary semantic entailment.
- A block occurs before PDF rendering or storage. The worker stops before form filling, clears approval and records safe diagnostics. The batch skips that posting. A cached generated file must match its recorded SHA-256 digest. Legacy generated attachments require regeneration. Explicitly pinned owner edits and the owner's base file follow the existing owner review path. The verifier protects the automated résumé publication path. It does not audit every manual edit or cover letter.
- An inbox message is classified on the new text after removing recognized quoted history. Conflicting cues, suspicious instructions and uncertain negative decisions go to review. Threshold tests accept explicitly calibrated distributions only. The critical promotion boundary is 0.35 and rejection and noise require 0.92. Current classifier margins do not support this interpretation. Calibration error stays null without calibrated data. Validate on a separate chronological calibration set before activating a probability-based production policy.
- Apply migration `8ae9742cd317` with the repository migration process before using the updated worker or API. The migration adds `eval_runs` and `llm_traces`. Downgrading removes both and their history. Export history before rolling back. No migration is run by the CLI. The live path writes stage observations in the owning transaction. The optional offline recorder writes one run and one aggregate trace per stage. Token counts can be null when a route has no usage information. Match latency excludes shared batch encoding. Worker tailoring latency includes proposal generation and verification, excluding PDF rendering. Input digests reduce exposure but can still be linkable.
- `packages.evals.feedback.outcomes` joins applications to the last observed match score at or before creation. This is an attribution estimate. A stored impression ID would provide stronger attribution. Dashboard skips in the first ten displayed cards produce review candidates in `<storage_root>/evals/hard_negatives.jsonl`. Undo removes the candidate. Notes and document contents stay out of this export. Inspect skips, delayed outcomes and duplicate listings before assigning relevance. Keep private exports out of Git.

See the [interview guide](../../docs/AI_ENGINEER_INTERVIEW.md) for the engineering questions these measurements raise.

## Live retrieval and application outcomes

With the local PostgreSQL and Ollama configuration, run the read-only checks below. Write outputs outside the public repository. The live retrieval report includes the effective benchmark switches and separates owner grades from model grades. Low owner-grade coverage yields an inconclusive comparison. The outcomes report uses timestamped match traces and a 14-day follow-up from confirmed submission. It reports recorded interview invitations, so inbox and manual outcome coverage still matter.

```sh
.venv/bin/python -m scripts.eval_live_retrieval /tmp/jobrunner-live-retrieval.json
.venv/bin/python -m scripts.eval_interview_outcomes /tmp/jobrunner-interview-outcomes.json
```

The additional `fixtures/matching_domains.jsonl` contains synthetic healthcare, finance and operations profiles. Keep its results separate from human-judged live retrieval.
