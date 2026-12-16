# Interview prep

Moved from the README on 2026-12-06, unchanged apart from links.

```bash
DEMO_INTERVIEW=1 make demo
```

1. In **Tracker**, open **Prepare for interview** on the synthetic application at `interview-demo.example.com`. Its invitation has already started a round, with "Schedule details are open." Choose **Reschedule or correct this round**, select the fixture invitation, and confirm its suggested date, time zone, and topics.
2. Open **What should I practice in the next hour?** and **Requirement coverage**. The synthetic guide supports Python practice, the repository excerpt supports a project discussion, and production Kubernetes appears as a gap. Expand **Research and sources** to see why the senior system-design report was discounted.
3. Start a mock interview, answer the question and follow-up, then review the three rubric comments. Record what was actually asked under **After the interview**. Use **Reschedule or correct this round** to preserve the earlier revision. Open **Research decisions and checkpoints** to inspect the worker's selected action and evidence count.

For a live application, an interview invitation that reaches the inbox starts a local plan by itself: no research, no model, and no date or topics until you confirm them. Use the same tracker action to confirm the round, or to start one from a phone note. With older submissions, select the version actually sent or mark it unknown. If the posting record is missing or changed, paste the description from your original copy. To run just interview work, start `.venv/bin/python -m apps.worker.run --only interview_prep`. Existing custom worker allowlists need **Interview prep** enabled in **Worker controls**.

Configure [Kaggle Qwen 27B](KAGGLE_ASSISTANT.md) and opt in on the confirmation form to use live planning and synthesis. The separate recruiter-mail checkbox controls inclusion of invitation or phone-note excerpts. The mock has its own per-turn sharing control. The browser shows the saved local plan and evidence during a provider outage. A queued retry continues from the last saved batch. After retries are exhausted, **Resume research** can enqueue that revision again. Set `INTERVIEW_BRAVE_API_KEY` for search, or supply public URLs for research without a search key.

Interview Coach generates feedback locally by default. Opt in to Kaggle for each answer you want sent for AI feedback.

For a reproducible Chromium check against the running demo, run
`cd apps/web && node e2e/interview-live.mjs`. Use `CHROMIUM_EXECUTABLE` to point at an existing Chromium binary.

## Compare retrieval and inspect recovery

```bash
# Local PostgreSQL migrated to head, with the Docker Compose Redis profile running.
.venv/bin/python -m pip install -e '.[redis]'
docker compose --profile redis up -d redis
# Use a clean demo database for the seeded comparison.
JOBRUNNER_ENV_FILE=storage/demo/demo.env .venv/bin/python -m scripts.interview_vectors compare --synthetic
RUN_REDIS_TESTS=1 .venv/bin/pytest -q tests/test_interview_prep.py tests/test_vector_backends.py
JOBRUNNER_ENV_FILE=storage/demo/demo.env .venv/bin/python -m scripts.eval_interview
```

Redis is optional. Set `INTERVIEW_QWEN_EMBEDDINGS=true` with the [local Qwen query embedder](VECTOR_BACKENDS.md) to index new evidence. For saved plans, run `python -m scripts.interview_vectors embed PLAN_ID`. The two cache namespaces are independent of the 384-dimensional posting index. Run `python -m scripts.interview_vectors sync postings` and `… sync interviews` to reconcile updates and deletions. Use `--batch-size` and `--max-batches` to checkpoint a partial pass, and `--rebuild` to recreate the selected cache. Set `QWEN_VECTOR_BACKEND=redis_hnsw` after syncing, and switch it back to `pgvector` to use the default PostgreSQL paths. The live comparator accepts `compare --application APP_ID --round ROUND_ID --company COMPANY_ID --query "a retrieval question"`, with repeatable `--query` flags.

**Measured in the local Linux workspace** with PostgreSQL 17.12, pgvector 0.8.0, Redis 7.4.7 and RediSearch 2.10.20. The three-vCPU AMD EPYC 9V74 seed-42 run used 512 synthetic 2,560-dimensional vectors per index and 24 queries per group. Times include PostgreSQL validation of Redis hits.

| Query group | Recall@10 | Exact PG p50 / p95 | Redis p50 / p95 |
| --- | ---: | ---: | ---: |
| Posting chunks | 1.000 | 10.95 / 13.25 ms | 5.83 / 9.07 ms |
| Company-filtered chunks | 1.000 | 6.09 / 9.27 ms | 4.86 / 8.54 ms |
| Application evidence | 1.000 | 6.22 / 8.92 ms | 6.50 / 9.30 ms |
| Application, company and round | 1.000 | 4.92 / 5.77 ms | 5.02 / 7.03 ms |

Sync took 0.73 s for postings and 0.57 s for interview evidence. Redis memory increased by 40.2 MB across both indexes and their hashes. Each vector index reported 10.28 MiB. PostgreSQL reported 3.38 MB for the posting vector relation and 3.30 MB for the interview vector relation. The queries reuse a small set of generated vectors. This run measures index fidelity and loopback cost. Representative production-corpus recall, end-to-end relevance, and live Kaggle latency need live data. PostgreSQL remains the default.

`tests/test_interview_prep.py` exercises the fixture's cited Python project, the unsupported production requirement, and interruption recovery. In the recovery case, the second worker attempt reuses the public excerpt checkpoint and completes the plan without re-reading it. Grade evidence from **Grade evidence relevance** on a plan. The evaluation command reports citation resolution, relevance of judged coverage excerpts, and the independent live label count separately from ANN recall. With at least 30 independent labels across five companies, it compares a ridge ranker and the baseline on a company-held-out judged pool in shadow. The workspace had **zero independent live labels**. No ranker was trained or promoted.
