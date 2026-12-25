# Language and country limits

Jobrunner reads English postings and English résumés, for a search in the United
States with California first. This page says what you can change, and what goes
wrong with another language. Each effect below was seen by running a made-up
German posting and résumé through the code on 2026-12-23.

## What you can change

These go in `.env`.

| Setting | What it does | Default |
|---|---|---|
| `SEARCH_US_ONLY` | Keeps the search inside the United States | `true` |
| `SEARCH_REMOTE_OUTSIDE_CALIFORNIA` | Outside California, shows a job only if it is remote. Used only while `SEARCH_US_ONLY` is on | `true` |
| `SEARCH_UNSTATED_LOCATION` | Also shows a job that names no California office and does not say it is remote, such as "United States". Used only while the two above are on | `false` |
| `CAREER_OPS_MAP_COUNTRY` | The two-letter country sent to the career-ops Map. Used only when `CAREER_OPS_MAP_TITLES` is set | `US` |

## What is read in English only

| What | Where | With another language |
|---|---|---|
| Résumé headings | `packages/tailor/parse.py`: `SECTION_PATTERNS` | No section is found, so no line can be tailored |
| Dates | `packages/tailor/dates.py`: `MONTHS`, `SEASONS` | "März 2021" is not read as a date |
| Requirement headings | `packages/tailor/ats.py`: `_REQUIREMENT_HEADING` | The whole posting is taken as the requirements, so everyday words count as skills to match |
| Accented letters | `packages/tailor/ats.py`: `requirement_terms` | A word is cut at the letter: "Über" becomes "ber" |
| Years of experience | `packages/matching/experience.py`: `_YEARS` | "Mindestens 5 Jahre" is not read. No minimum is shown |
| Sponsorship and citizenship | `packages/matching/eligibility.py`: `_NO_SPONSORSHIP`, `_SPONSORSHIP_AVAILABLE`, `_CITIZENSHIP_WORDS` | Shown as "unstated", even when the posting refuses. An unknown is never treated as a yes |
| Cover letter openings | `packages/tailor/cover.py`: `_DEAD_OPENERS` | A stock opening such as "Hiermit bewerbe ich mich" is let through |

## What is fixed to one place

The dashboard shows dates in Pacific Time (`CALENDAR_TZ` in
`packages/career/contracts.py` and `apps/web/src/lib/calendar.ts`) and writes
numbers and money the American way. Neither is a setting.

## Before a language is added

Every row above is a list of English words. A person who speaks the language has
to write and check each one. A word-for-word translation is not enough: sentences
are put together differently, and a missed "we cannot sponsor" sends someone to
the wrong job.
