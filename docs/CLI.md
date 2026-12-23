# The `jobrunner` command

Check, preview and plan from a terminal, without the dashboard. For people and
for agents such as Codex.

It asks the local API, as the MCP tools do, so `make api` has to be running.
`doctor`, `setup` and `settings` are the exceptions: they read this computer
directly, and none of them prints a setting's value. [SETUP.md](SETUP.md) is the
guide for a first run.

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
| have a model reword one line | `jobrunner propose POSTING LINE "say the result first"` |
| see what is waiting for my decision, and where to decide | `jobrunner review` |

`POSTING` is an id from `shortlist`. `LINE` is an id from `plan`, such as
`experience:3`. With several profiles, add `--profile` with a label or an id.
Each command has `--help` with an example. After the entry point is added to an
existing checkout, `jobrunner` appears once the project is installed again;
until then `python -m apps.cli` is the same command.

## For scripts and agents

`--json` prints JSON and nothing else on stdout. Errors and notices go to
stderr, and a command that ends in an error prints nothing on stdout.

| Exit code | Meaning |
|---|---|
| 0 | Done |
| 1 | Failed. For `doctor`, a required check failed. For `settings --check`, it found a mistake. For `propose`, no safe change was found, and the reason is in the output |
| 2 | Wrong use, including several profiles and no `--profile` |
| 3 | The API is not running |
| 4 | Waiting for the owner: `review` found something, `setup` has a step left, or `propose` needs `--yes` |

## What it will not do

No command approves, submits, starts a crawl or saves a résumé. Every request
it can make is in `Route` in `apps/cli/api.py`, and `tests/test_cli.py` checks
that list.

`propose` names the provider before anything is sent. A provider that is not on
this computer needs `--yes`; without it nothing is sent and the exit code is 4.
An agent should ask the owner before adding `--yes`. The proposal is only shown:
accept a change in the dashboard's résumé studio.
