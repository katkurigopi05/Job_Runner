# Database-question evaluator (brief 310)

    ./run_eval.py --worktree PATH --set dev|opened|sealed --out FILE     # about 15 seconds
    python3 -B -m unittest test_judge                             # the judge's own checks

It seeds `jobrunner_test_eval` (dropping what is there), then asks each case on `POST /chat`
and `POST /chat/stream`, and checks the matching `posting_stats` MCP call. One run at a time:
a second one refuses. Every model, embedder and outside connection fails and is counted.

- **dev/** is yours to read and tune against. `dataset.json` holds postings A-N, `cases.json` the
  questions, and `variants` the row changes. In a case, `any_of` lists the first numbers accepted,
  `also` numbers that must be visible, `lost` numbers a dropped filter gives, and `filters` words
  the reply must use to state the filter. `*_ids` name the postings behind each number.
- **opened/** holds the three retired blind sets, yours to read: `s001`-`s091` (brief 315), `b001`-`b091`
  (brief 318) and `c001`-`c091` (brief 328). A case with its own `chats` is asked only in those. `fixture.py` holds their rows and counts them; the sealed set asks new questions of the same rows.
- **sealed** prints totals by family only. Do not open `../eval-sealed/`; a question that gets out
  becomes a development case and needs a fresh replacement. `SEALED.sha256` is checked on each run.
- Either is right where a question has two fair readings: `any_of` lists them, `wide` marks a role group's
  number (the reply must call it a group), `parts` lets each job come before the total, and `names` is what
  a refusal must name. A date window must say its days ("last 7 days", or dates), not only "last week".
- A case passes when every chat (fresh, after an unrelated turn, after a similar earlier question)
  passes on both routes. The number comes first, before any "Searched N of N" line, with its scope.
- Coverage is the share of answerable cases given a number at all. Explaining a limit can pass a
  case but never counts as coverage.
- `evaluator` in the output identifies the judge. Compare only runs that share it.
- Not covered: the dashboard.
