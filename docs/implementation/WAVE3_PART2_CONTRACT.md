# Wave 3, part 2 contract

Draft for lead and owner approval. Part 2 covers résumé intelligence (D).
New ATS readers and Dice in the feed (C) are part 2a, codex-3's brief 115,
and are not in this contract.

## D. Résumé intelligence

Four read-only views on a tailored résumé at review: an explanation for each
change, transferable skills, contradiction checks and a seniority check.

### Rules every part keeps

- **Nothing in D writes a résumé.** No part of D adds, removes or rewords a
  line of a résumé, a cover letter, an academic CV or a form answer. Its output
  is shown on the review screen and over MCP and goes nowhere else: never into
  the rendered PDF/DOCX, the tailoring prompt, the ATS form, an uploaded file
  or a log line.
- **No model writes any of it.** Every view is computed in code from material
  already on the machine: the base résumé, §2.1's sources, the posting, the
  tailored version and the guard's own checks. No LLM call, no network call,
  so nothing new leaves the machine (§2.8) and no prose can claim a fact.
- **D never changes what the guard keeps or refuses.** With the guard on or
  off, the same rewrite produces the same résumé with D merged as without it.
  `tests/test_no_fabrication.py` passes unchanged, with the guard on.
- **Sources are §2.1's sources, attributed as §2.1 attributes them.** A
  résumé entry backs its own bullets and shared source sections. A project's
  GitHub metadata and linked-repository evidence back that project's entry
  only, named through `packages/github/manifests.py`, `infrastructure.py` and
  `file_evidence.py`. Never a README, prose description, document, another
  entry, an employer or a fork. D may cite a source; it never widens one.
- **§2.2 answers stay verbatim.** D may say a résumé and the profile disagree.
  It never edits either, never proposes wording for a work-authorization or
  employment-history answer, and never feeds one to a model.
- **Out of scope:** the academic CV (no line of it is rewritten), cover
  letters, and anything that would auto-correct a finding.

### D1. Explanation for each change

For every changed line of the review diff, one `ChangeExplanationOut`:

- `line_id`, `section`, `before`, `after` (text already on the review screen).
- `kinds`: any of `rephrase`, `reorder`, `emphasis`, `keyword`.
- `terms`: each posting term the change introduced or moved up, with
  `status: backed | unverified` and, when backed, `source`:
  `{kind: resume_entry | shared_section | project_metadata | repo_evidence,
  ref, excerpt}`. `ref` names the résumé entry, or the project and the evidence
  file and table row that named the tool. `excerpt` is at most 200 characters
  of the source as written.
- `guard`: `on | off`, as the version was tailored.

Built by re-running the guard's existing per-term checks on (source, before,
after). If those checks return only a verdict, the build extends them to also
return the evidence they matched, with every verdict unchanged. An unverified
term (guard off only) says "no source backs '<term>'", the same fact the diff
line already lists. No explanation is invented for a line the checks cannot
attribute; it shows `terms: []` and kind `rephrase`.

May be shown: the fields above. Never written: any of it.

### D2. Transferable skills

For each posting requirement the tailored résumé does not back, a
`TransferableSkillOut`: `posting_term`, `backed_skill`, `source` (as in D1),
`reason`. A pair appears only when it is in a fixed table,
`packages/tailor/transferable.py`, of `(posting_term, backed_skill, reason)`
rows written and reviewed in a pull request, like the vocabularies §2.1
names. No embedding, skill-graph or model similarity proposes a pair, and
the backed skill must be backed for this résumé by a §2.1 source.

May be shown: "The posting asks for Kotlin. Your résumé backs Java (Projects:
<entry>). Related because: both JVM languages." Never written: the posting term,
the relation or the reason. With the guard on the term stays out of the
résumé. With it off, the rewrite prompt's unbacked-term offer is exactly
what it is today, and the table is not passed to it.

### D3. Contradiction checks

`ContradictionOut`: `id` (stable hash of kind and refs), `kind`, `severity:
blocking | warning | info`, `origin: rewrite | owner_edit`, `refs`, `message`.
Kinds, each compared against the base résumé and its sources:

| kind | finding | severity |
|---|---|---|
| `fact_changed` | employer, title, date, credential or figure differs from source | blocking if `rewrite`, info if `owner_edit` |
| `fact_dropped` | a technology, figure or fact in the source is missing from the rewrite | blocking if `rewrite` |
| `date_order` | an end date before its start, or a future date | warning |
| `date_overlap` | two full-time roles overlap | info |
| `tenure_claim` | "N+ years of X" exceeds the dated evidence for X | blocking if `rewrite`, else warning |
| `summary_unbacked` | the summary names a skill or tenure no source backs | blocking with guard on, warning with guard off |
| `profile_mismatch` | résumé employer or dates disagree with the profile's employment history | warning |

The guard already refuses most `rewrite` cases while it is on, so D3 is a
second net. A blocking finding disables approval of that application until the
owner edits the line or acknowledges the finding. An acknowledgment records the
finding `id`, the tailored version and the time. It never changes the
résumé, the status or the guard. §2.3 is unchanged: approval is still the
owner's explicit act, and D3 can only withhold it, never give it.

### D4. Seniority check

`SeniorityOut`: posting side `level` (`intern | junior | mid | senior | staff |
principal | unknown`) and `years_required` (nullable), read with the existing
experience reading in `packages/matching` (no new parser); résumé side
`years_dated` (nullable) and `titles`. `years_dated` is the union of
non-overlapping dated Experience ranges, internships counted separately. A
résumé with no dated Experience is `null`, never `0`. Plus `gap` (`meets |
below | above | unknown`) and a message.

It also lists any `rewrite` line that raised seniority wording against its
source (for example "contributed to" becoming "led"), which the guard counts as
raising a claim.

May be shown: both sides and the gap. Never written: a title, a level word, a
years figure, or any softening or strengthening of one.

## Routes and models

- `GET /applications/{application_id}/resume/insights` returns
  `ResumeInsightsOut`: `tailored_version_id`, `insight_version` (int constant,
  bumped when a rule changes), `guard`, `explanations: list[ChangeExplanationOut]`,
  `transferable: list[TransferableSkillOut]`, `contradictions:
  list[ContradictionOut]` (each with `acknowledged_at`), `seniority:
  SeniorityOut`. Computed on request from the current tailored version and
  never cached: it is deterministic and local. Optional
  `?version_id=` reads an earlier tailored version of that application.
- `POST /applications/{application_id}/resume/insights/acknowledgments` with
  `FindingAcknowledgmentIn {tailored_version_id, finding_id}`. Returns `201`
  with the finding, or `200` if already acknowledged (idempotent).
- The approval route (and `approve_application` over MCP) refuses while a
  blocking finding on the current version is unacknowledged.
- MCP: `inspect_application_resume` gains an `insights` field with the same
  `ResumeInsightsOut`. Acknowledging stays dashboard-only, as an owner act.
- Dashboard review screen: a per-line popover on the diff for D1, and one
  panel with D2, D3 (acknowledge button on blocking findings) and D4.
- All routes use the existing owner authorization. All models are Pydantic;
  no bare dicts cross a module edge (§10). Responses carry résumé text, so no
  route logs its body.

## Migration

One table, `resume_finding_acknowledgments`: UUID `id`, `application_id` FK,
`tailored_version_id` FK, `finding_id` text, `insight_version` int,
`acknowledged_at`. Unique on `(tailored_version_id, finding_id)`. No backfill.
A new tailored version, from re-tailoring or an edit at review, starts with no
acknowledgments, so a blocking finding has to be re-acknowledged against the
text that will be sent. Downgrade drops the table. No other schema change.

## Errors (§10)

`{"error":{"code","message"}}`. `unauthorized` for owner-auth failure;
`invalid_request` for a malformed ID, a missing field or a finding ID not
present in the current insights; `not_found` for an absent application or a
version not belonging to it; `invalid_state` for insights requested before a
tailored version exists, an acknowledgment against a version that is no longer
current, acknowledging a non-blocking finding, and approval refused for an
unacknowledged blocking finding (message names the count and kinds, never the
résumé text); `internal_error` for unexpected failure. `rate_limited` does not
apply: nothing here calls out.

## Acceptance

1. **Guard unchanged.** `tests/test_no_fabrication.py` passes as is. For a
   fixture set of rewrites, guard on and off, the kept and refused lines are
   identical with D merged and without it.
2. **Nothing written.** The rendered résumé bytes, the tailoring prompt and the
   ATS fill payload are byte-identical with and without insights computed;
   no insight string appears in any of them or in captured logs.
3. **D1.** Every changed fixture line has one explanation; backed terms cite
   the exact entry or evidence file and table row; a project tool never cites
   an employer entry; a README-only or fork-only term is unverified; guard-off
   unverified terms match the diff's unverified list one for one.
4. **D2.** A pair appears only when it is in the table and its backed skill is
   backed for this résumé; a pair whose backed skill is unbacked is absent;
   the guard-off prompt is identical with and without the table.
5. **D3.** One fixture per kind and origin, with the stated severity; owner
   edits are never blocking; a profile mismatch leaves both profile and résumé
   untouched; finding IDs are stable across recomputation.
6. **D4.** Level and years read with the existing experience reading; no dated
   Experience gives `null`; overlap is not double-counted; a "contributed" to
   "led" rewrite is listed.
7. **Approval.** Blocked with an unacknowledged blocking finding (API and MCP,
   §10 `invalid_state`); allowed after acknowledgment; a new version re-blocks;
   repeated acknowledgment is idempotent; `AUTO_SUBMIT` never acknowledges.
8. **Routes and migration.** Each §10 case above; no network or model call
   during a request (StubProvider unused, outbound blocked); upgrade and
   downgrade with existing applications.
9. **Dashboard.** Popover per diff line, panel sections, acknowledge flow,
   approve button disabled then enabled, state kept across reload.

## Ownership

- Codex builds, after lead and owner approval: the lead assigns D to a Codex
  agent once part 2a's adapter work no longer shares files with it.
- kaggle-1 may take one single-file task at a time: the transferable-table
  tests, the seniority tests, the contradiction-kind fixtures, or the
  acknowledgment-route validation tests. It may do a first-pass review of
  acceptance 1 and 2.
- Claude reviews the guard and §2.1 boundaries before merge.

## Owner's decisions (2026-12-20)

1. **Blocking findings withhold approval** until the owner acknowledges them,
   on the dashboard and over MCP's `approve_application`.
2. **The transferable table starts with about 50 pairs.** kaggle-1 drafts them
   from the 2026-12-10 skill gaps and the role bases' backed skills, and the
   owner approves or strikes each one in the PR.
3. **The guard-off rewrite prompt never reads the table.** D2 is shown at review only.
4. **Internships and academic research positions are shown separately** and
   are not counted in `years_dated`.
5. **A profile mismatch on a §2.2 answer** (work authorization, sponsorship,
   employment history) **is blocking, and it cannot be acknowledged away.**
   Approval is refused until the tailored résumé or the profile is fixed so
   that they agree. Other blocking findings can be acknowledged.
