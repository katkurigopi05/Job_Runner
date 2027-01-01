# The `jobrunner` command

Check, preview and plan from a terminal, without the dashboard. For people and
for agents such as Codex.

Most commands require the local API (`make api`). `doctor`, `setup`,
`settings` and `export --read` work with the API stopped. Settings checks report
line numbers and known setting names. Database diagnostics may show the
connection address with the password removed.
[SETUP.md](SETUP.md) covers the first run.

| I want to | Command |
|---|---|
| see which first-run steps are done, and the next command | `jobrunner setup` |
| find a mistake in `.env` | `jobrunner settings --check` |
| see which settings I changed from the defaults | `jobrunner settings` |
| check this computer's setup | `jobrunner doctor` |
| see whether the crawler is working and how fresh postings are | `jobrunner status` |
| see what company discovery has left to do, without starting it | `jobrunner discover --preview` |
| list my best postings, with their ids | `jobrunner shortlist --limit 5 --undecided` |
| see why a posting is ranked where it is | `jobrunner explain POSTING` |
| see what my résumé should lead with, and the ids of its lines | `jobrunner plan POSTING` |
| have a model reword one line (add `--yes` for a nonlocal provider) | `jobrunner propose POSTING LINE "say the result first"` |
| see what is waiting for my decision, and where to decide | `jobrunner review` |
| keep one application as a folder with private details redacted where detected | `jobrunner export APPLICATION DIR` |
| check that folder and read its summary, with the API down | `jobrunner export --read DIR` |
| save a résumé as a file | `jobrunner render RESUME --format pdf --out resume.pdf` |

`POSTING` is an id from `shortlist`. `LINE` is an id from `plan`, such as
`experience:3`. `APPLICATION` is an id from `review --json`, or from the
address of its dashboard page. For `RESUME`, use the top-level
`approved_resume_id` in the export's `history.json`. With several profiles, use
`--profile` with a label or ID on `shortlist`, `explain`, `plan` and `propose`.
Each command has `--help` with an example. After the entry point is added to an
existing checkout, `jobrunner` appears once the project is installed again;
until then `python -m apps.cli` is the same command.

## For scripts and agents

With `--json`, command results are JSON on stdout, including findings from
`settings --check` when it exits 1. Notices and command exceptions go to
stderr. A command that raises an exception leaves stdout empty.

| Exit code | Meaning |
|---|---|
| 0 | Done |
| 1 | Failed. For `doctor`, a required check failed. For `settings --check`, it found a mistake. For `propose`, no safe change was found, and the reason is in the output |
| 2 | Wrong use, including several profiles and no `--profile` |
| 3 | The API is not running |
| 4 | Waiting for the owner: `review` found something, `setup` has a step left, or `propose` or `export --include-private` needs `--yes` |

## The same answers as the dashboard

`shortlist` leaves out jobs you already applied to, as the Matches page does;
`explain` still reads one by its id. `plan` is the plan the résumé studio opens
with, except that it never reads GitHub live. `review` lists what the review
page lists, waiting longest first. `tests/test_one_job_both_ways.py` compares them.

## Files it writes

`export` makes a new folder and never writes over an existing one. It holds the
posting, the decision, the history, and the text of the approved résumé and
cover letter. The default export attempts to redact contact details, salary
and work authorization answers, and recruiter mail. In `job.md`, it looks for
your name, contact details and links. Alternate spellings and fragments of
private text can remain. Review every file before sharing the folder.

`--include-private` keeps all of that and adds the approved files themselves.
Without `--yes` it says so, writes nothing, and the exit code is 4.

`render` takes `pdf`, `docx`, `txt` or `latex`. TXT is extracted from the
downloaded résumé artifact. LaTeX needs a version whose file prints only what is
saved with it, which every version made here does.
All formats may contain your contact details. Use `--force` to replace an
existing file.

## What it will not do

No command approves, submits, starts a crawl or saves a résumé in Job Runner. Every request
it can make is in `Route` in `apps/cli/api.py`, and `tests/test_cli.py` checks
that list.

`propose` names the provider before anything is sent. A provider that is not on
this computer needs `--yes`; without it nothing is sent and the exit code is 4.
An agent should ask the owner before adding `--yes`. The proposal is only shown:
accept a change in the dashboard's résumé studio.
