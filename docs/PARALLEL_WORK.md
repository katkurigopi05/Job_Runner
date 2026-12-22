# Parallel work and pull requests

## Current workflow

- Start a new branch in its own worktree from freshly fetched `origin/main`.
  Leave the interactive checkout and any uncommitted edits alone.
- Group related changes that edit the same lists or registrations in one PR.
  Keep separate commits for each feature. Independent changes can proceed
  in separate PRs.
- Give one person or agent responsibility for shared edits. For example,
  each crawler reader can have its own module, fixtures and tests. The
  integrator adds all readers to the source schema, dashboard filters,
  discovery and extraction registries, shared test cases and Makefile once.
- Let the agent handle fetches, check results and routine conflict resolution
  within the authorized work. Ask the owner when the intended behavior is
  unclear. Preserve both changes when they are compatible.
- A branch falling behind is fine. If upstream touches the same behavior,
  test the combined result before merging. Update the branch for a conflict,
  dependency or integration failure. Avoid refreshing every open PR after
  each merge.
- Run `make gate-0` before pushing. Both GitHub checks (backend gates and
  dashboard) remain required. For an authorized, reviewed PR, follow the
  [merge steps](#merging-a-reviewed-pr) below.

Never commit directly to `main`. Keep the rules in `CLAUDE.md` §2 intact.
If a change would violate one of them, stop and ask the owner.

## Before you start: a worktree of your own

Every agent works in its own git worktree. Not a branch in the shared
checkout — a worktree.

```bash
cd /path/to/Job_Runner
make worktree NAME=<short-name> BRANCH=<branch-name>
```

This fetches main, creates the worktree, links the venv and prints the variables
to export. Three things break `make gate-0` in a fresh worktree and all three
have already happened:

- **No `.venv`**, so every `$(PY)/` command fails with "No such file".
- **No `.env`.** It is gitignored, so it does not travel with a worktree, and
  alembic cannot reach the database — `check-migrations` fails on
  `InvalidPasswordError` before a single test runs. Export `DATABASE_URL`,
  `TEST_DATABASE_URL`, and `VAULT_KEY` instead of copying the file: one secret,
  one location, and a second copy is a secret waiting to be committed from a
  directory nobody is watching. If the installation uses an external settings
  file, export its existing `JOBRUNNER_ENV_FILE` pointer instead.
- **A system python that is not the project's 3.12.** An agent reported
  Playwright missing when it is installed and working; it had checked 3.14.

The main checkout at `~/Desktop/Job_Runner` belongs to whoever is driving
interactively. An agent that starts editing there shares an index and a working
tree with them: same files, same staged changes, and git offers no protection
because it is one repository. This has already happened once — an agent
reported it was on another agent's feature branch, in that checkout, about to
begin.

**Always run `.venv/bin/python`, never bare `python3`.** The system interpreter
on this machine is 3.14; the project needs the 3.12 venv. An agent that checked
`python -m playwright --version` against system Python reported Playwright
missing when it is installed and working — and would also have failed to run
the test suite, since `make gate-0` uses `.venv/bin`.

## Example ownership split from earlier work

| Stream | Owns | Must not touch |
|---|---|---|
| **5 — Workable** | `packages/ats/workable.py`, `registry.py`, `tests/test_workable.py` | `apps/**`, `packages/core/schemas.py`, `packages/tailor/**` |
| **6 — Tailoring** | `packages/tailor/**`, `tests/test_no_fabrication.py`, `tests/test_keywords.py` | `apps/**`, `packages/ats/**`, `packages/core/schemas.py` |
| **Interactive** | `apps/**`, `packages/core/schemas.py`, routers, docs | the other two streams' files |

**Streams 5 and 6 never touch shared files.** Those are the ones safe to hand
to an agent working unattended in its own session.

### Shared files

Neither background stream touches these. They belong to whoever is driving
interactively, and they are listed so an agent recognises when it has wandered
out of its lane:

- `packages/core/schemas.py` — **append only**, at the end of the relevant
  section. Never reorder or reformat existing models.
- `apps/api/main.py` — one line each to register a router.
- `apps/web/src/lib/api.ts` — append types and one entry to the `api` object.
- `apps/web/src/app/layout.tsx` — one `NAV` entry each.
- `Makefile`, `.github/workflows/ci.yml` — one gate line each.

If a stream genuinely needs one of these, stop and ask rather than editing it.
A conflict here costs more than the wait — these are the files every surface
reads, and a botched merge in `schemas.py` breaks the API, the worker, and the
dashboard at once.

---

## Streams 1–4 — done

The first split is finished and merged. Kept here in one line each, because the
reasoning is in the PRs and the value now is knowing what was tried.

1. **react-select options** — Greenhouse renders dropdowns as `input
   role="combobox"` with no `<option>`. Options are read by opening the menu.
   The follow-up fix (`0622cb7`) prompted the merge checks below.
2. **Seed slugs** — 21 of 50 registry entries were dead boards. Removed, with
   `make validate-seeds` to check the rest. A 404 board yields zero postings,
   which reads identically to "nothing new".
3. **Tracker** — `packages/inbox/` was complete and unreachable; it now has a
   router and a `/tracker` board grouped by outcome rather than status.
4. **Match feed and diff** — both were gate requirements with working backends
   and no interface. Tailoring was never invoked at all.

---

## Stream 5 — Workable adapter

**Owns** `packages/ats/workable.py`, `packages/ats/registry.py`,
`tests/test_workable.py`. Touches nothing else.

§8 names four adapters in build order — Greenhouse, Lever, Ashby, Workable —
and the first three exist. Any posting outside them fails as
`unsupported_site`.

**Build it against a live posting, not a fixture written from memory.** This is
not a preference. Every adapter so far turned out structurally different in a
way nobody predicted:

| | |
|---|---|
| Greenhouse | a real form, every dropdown react-select with no `<option>` |
| Lever | a real form, native `<select>` |
| Ashby | **no `<form>` element at all** |

The react-select bug survived a green suite for weeks because its fixture was
hand-written and more polite than the real DOM.

**Done when** `make gate-0` passes and the tests are trimmed from markup that
was actually observed.

`fill()` and `submit()` no longer raise `NotImplementedError` on any adapter.
The refusal was right while nothing verified them — an unverified fill path
puts unchecked values on a real application, which is worse than an honest gap
— and what replaced it is `tests/test_adapter_fill.py`, which holds all four to
one contract against each ATS's own markup. The mechanics live once in
`packages/ats/form.py`; what differs per ATS is how the form is found and what
the fields are called, and `enumerate_fields` has answered both by then.

Still unverified against a live form, and stated rather than implied: every
apply route mounts a captcha, so the fill path is proven against recorded and
observed markup, not against a submission.

Expect a captcha. All three existing ATSes mount one at the apply stage; §2.5
says stop, never route around.

---

## Stream 6 — tailoring quality

**Owns** `packages/tailor/**`, `tests/test_no_fabrication.py`,
`tests/test_keywords.py`.

Tailoring is safe and not yet good. `scripts/bench_tailor.py` measured four
local models and found three gaps the guard misses.

**Scope claims.** Models write "Owned high-reliability backend services" and
"Led a team" when the résumé says neither. §2.1 enumerates *skill, employer,
date, credential, metric* — so these pass the letter and break the spirit. A
hiring manager reads "Led" as a claim about scope.

**Morphological variants.** The off-limits check is exact-token. A posting said
`scale`, a model wrote `scalability`, and it passed.

**Cover letter.** §9 Phase 3 lists it. It does not exist.

**Done when** `make gate-0` and `make gate-3` pass and the benchmark shows
fewer accepted-but-wrong rewrites. Report the before/after table — and print
the rewrites, because the numbers mislead on their own: `phi3:mini` currently
scores best on every metric and writes the worst output.

---

## Merging a reviewed PR

A react-select PR landed without its final fix (`0622cb7`). The fix was on
the branch but missing from main. Check the published head against
the reviewed commit before requesting a merge. Run this from the reviewed
branch, with `PR` set to the pull request number.

```bash
reviewed=$(git rev-parse HEAD) &&
  test "$(gh pr view "$PR" --json headRefOid --jq .headRefOid)" = "$reviewed" &&
  gh pr merge "$PR" --auto --merge --match-head-commit "$reviewed"
```

This can merge immediately if the checks already passed. If the branch
changes, review the new head. Once GitHub reports the PR merged, verify the
reviewed commit landed without switching the interactive checkout.

```bash
git fetch origin main && git merge-base --is-ancestor "$reviewed" origin/main
```

Check the intended behavior on the merged revision as well. Investigate a
failure on main before merging another change to the same area.

## Sessions and context

Agents cannot reliably see their own limits. Asked directly, one answered
UNCERTAIN to every limit question while its host was displaying `30% context
left` on the same screen. The telemetry exists; the model has no access to it.

**So the human watches the meter, not the agent.** Practical rules:

- Start a stream in a **fresh session**. Context resets to full immediately;
  waiting for a quota window to roll over is usually unnecessary, because
  context is the constraint that binds first and the one a new session clears.
- Assign **one stream per session**. Two is where it gets tight.
- **Do not have agents read `CLAUDE.md` whole.** It is over 500 lines and grows
  every time a decision is recorded. An agent reading it in full pays for the
  entire spec to learn about one stream. Point at sections.
- Size every task so it is **safe to abandon**. Small commits, each
  independently mergeable. No stream that only pays off if it runs to
  completion — because nobody can see the ceiling coming.
