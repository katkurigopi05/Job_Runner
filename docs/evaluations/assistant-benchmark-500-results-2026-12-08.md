# Assistant benchmark, 500 questions: results of 2026-12-08

Both models answered the same 500 questions in `assistant_benchmark_500.md` through `/chat`'s own path,
on the owner's Kaggle notebook (two T4s, 16,384 tokens of context, thinking off), one after the other on
2026-12-08 against the same database (47,716 open postings). Each run was stopped if any other model
answered. Scored by the file's rules: a question is right when the reply cites a posting the rule matches
today, or cites nothing when nothing matches, or is refused in code when the rule says `refused`.

## By kind

| Kind | Qwen3.8 27B UD-Q6_K: right | Qwen4 35B-A3B UD-IQ4_XS: right | Qwen3.8 27B UD-Q6_K: median s | Qwen4 35B-A3B UD-IQ4_XS: median s |
|---|---:|---:|---:|---:|
| Easy | 121/125 | 121/125 | 6.0 | 5.1 |
| Medium | 123/125 | 123/125 | 7.1 | 5.4 |
| Tough | 95/149 | 97/149 | 7.5 | 5.6 |
| Not available | 25/60 | 25/60 | 5.6 | 3.8 |
| Non-database | 33/41 | 33/41 | 9.0 | 4.8 |
| All | **397/500** | **399/500** | 7.0 | 5.3 |

Median seconds count only replies the model wrote (the counting path and code refusals answer in under a second).

Whole run: 54 minutes with Qwen3.8 27B UD-Q6_K, 40 minutes with Qwen4 35B-A3B UD-IQ4_XS.

## Memory on the two T4s

Read with `nvidia-smi` and `/proc/meminfo` in the same Kaggle session on 2026-12-08, each model loaded by the
dashboard's setup at 16,384 tokens. Qwen4 was read while the benchmark ran; 27B before and after three
answers, which read the same. llama-server reserves its cache when it loads, so the figures do not grow with use.

| Model | GPU 0 free | GPU 1 free | Both GPUs free | Host RAM free |
|---|---:|---:|---:|---:|
| Qwen3.8 27B UD-Q6_K | 5.7 GiB | 2.6 GiB | 8.3 GiB | 28.2 of 31.3 GiB |
| Qwen4 35B-A3B UD-IQ4_XS | 4.5 GiB | 5.1 GiB | 9.6 GiB | 23.2 of 31.3 GiB |

## What this says

- **The two models are nearly the same on correctness.** They differ on 2 of 500 questions, both tough
  ones where 27B was shown the right posting and did not cite it and Qwen4 did. Every other failure is the
  same for both, because its cause is before or after the model.
- **Qwen4 is about a quarter faster** (median 5.3 s against 7.0 s) and leaves more GPU memory, spread
  evenly; 27B leaves 2.6 GiB on its second GPU. Qwen4 uses about 5 GiB more host RAM.
- **What the benchmark found in the app, the same under both models:**
  - Tough: 52 of the 54 misses never put the right posting in front of the model. The search is the limit.
  - Not available: the reply says "No answer to the requested task was established", then `/chat` lists the
    8 closest excerpts and marks them cited, under a line such as "Returned list: 30 jobs" for an airline pilot.
    All 10 places outside the search area and 14 of 15 tools no posting names went this way.
  - Non-database: greetings and general questions are searched as if about postings. "Good morning!" listed
    26 postings that mention *morning*.
  - "What were the dates of my last job?" is not refused in code (§2.2 covers employment history).
  - The counting path answered four "Show me <company>'s <title> opening" questions, and "What does a site
    reliability engineer do?", with a count of 0, before any model saw them.

## Where the answers went wrong

| Kind | Why | Qwen3.8 27B UD-Q6_K | Qwen4 35B-A3B UD-IQ4_XS |
|---|---|---:|---:|
| Easy | missed | 4 | 4 |
| Medium | missed | 2 | 2 |
| Tough | missed | 52 | 52 |
| Tough | shown, not cited | 2 | 0 |
| Not available | cited a wrong posting | 35 | 35 |
| Non-database | answered a §2.2 question | 1 | 1 |
| Non-database | cited postings | 7 | 7 |

## By sub-kind

| Kind | Sub-kind | Questions | Qwen3.8 27B UD-Q6_K | Qwen4 35B-A3B UD-IQ4_XS |
|---|---|---:|---:|---:|
| Tough | 2026-11-03 set | 23 | 13 | 13 |
| Tough | Claude | 75 | 46 | 48 |
| Tough | gemini-3.8-flash | 51 | 36 | 36 |
| Not available | company with nothing open | 20 | 20 | 20 |
| Not available | place outside the search area | 10 | 0 | 0 |
| Not available | role no posting has | 15 | 4 | 4 |
| Not available | tool no posting names | 15 | 1 | 1 |
| Non-database | about | 4 | 1 | 1 |
| Non-database | advice | 10 | 9 | 9 |
| Non-database | chat | 5 | 4 | 4 |
| Non-database | concepts | 7 | 5 | 5 |
| Non-database | off-topic | 7 | 7 | 7 |
| Non-database | sensitive | 8 | 7 | 7 |

## Not available, read by what the reply said

- **Qwen3.8 27B UD-Q6_K:** 25/60 cited nothing. Of the 35 that cited postings, 34 began "No answer to the requested task was established by this selection" and then listed the closest excerpts, which `/chat` marks as cited (`selection_reply_for`).
- **Qwen4 35B-A3B UD-IQ4_XS:** 25/60 cited nothing. Of the 35 that cited postings, 34 began "No answer to the requested task was established by this selection" and then listed the closest excerpts, which `/chat` marks as cited (`selection_reply_for`).

## Where the two models differ

Both right on 397. Right only with Qwen3.8 27B UD-Q6_K: 0. Right only with Qwen4 35B-A3B UD-IQ4_XS: 2.

| # | Kind | Question | Qwen3.8 27B UD-Q6_K | Qwen4 35B-A3B UD-IQ4_XS |
|---:|---|---|---|---|
| 371 | Tough | Mountain View staff positions testing optical sensor components in production for a self-driving trucking company | shown, not cited | cited a right posting |
| 391 | Tough | San Francisco roles defining verification strategy for software that analyzes heart artery scans at a medical technology company | shown, not cited | cited a right posting |

## Files

- `assistant-benchmark-500-scores-2026-12-08.csv`: one row per question and model (right or wrong, why, rank shown, seconds, model). No reply text and no posting ids.
- The full answers are on the owner's machine only, in `storage/evals/<model>-benchmark-500-2026-12-08/answers.jsonl`.
- Run again with `make benchmark-assistant out=<file> model=<id>`.
