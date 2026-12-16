"use client";

import { useState, type FormEvent } from "react";
import { ApiError, request } from "@/lib/api";
import { APPLY_LINK } from "@/lib/external";

type DiceQuery = {
  keyword: string;
  location?: string;
  workplace?: string;
  employment?: string;
  posted_date?: string;
  willing_to_sponsor?: true;
};

type DiceResults = {
  jobs: {
    id: string;
    title: string;
    company: string | null;
    location: string | null;
    workplace_types: string[];
    employment: string | null;
    salary: string | null;
    posted_date: string | null;
    posting_url: string;
    apply_url: string | null;
  }[];
  page: number;
  has_more: boolean;
  total: number | null;
};

const field = "mt-1 block w-full rounded-[var(--radius)] border border-rule bg-paper px-3 py-2 text-sm text-ink";
const button = "rounded-[var(--radius)] border border-rule px-3 py-2 text-sm font-medium hover:bg-paper disabled:opacity-50";

export function DiceSearch() {
  const [search, setSearch] = useState<{ query: DiceQuery; results: DiceResults } | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(query: DiceQuery, page: number) {
    if (pending) return;
    setPending(true);
    setError(null);
    try {
      const results = await request<DiceResults>("/postings/dice/search", {
        method: "POST",
        body: JSON.stringify({ ...query, page }),
      });
      setSearch({ query, results });
    } catch (err) {
      setError(err instanceof ApiError && err.code === "invalid_request"
        ? "Check your search terms and filters."
        : "Dice search is unavailable. Try again in a moment.");
    } finally {
      setPending(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const value = (name: string) => String(form.get(name) ?? "").trim();
    const keyword = value("keyword");
    if (!keyword) {
      setError("Enter a job title or keyword.");
      return;
    }
    void run({
      keyword,
      location: value("location") || undefined,
      workplace: value("workplace") || undefined,
      employment: value("employment") || undefined,
      posted_date: value("posted_date") || undefined,
      willing_to_sponsor: form.has("willing_to_sponsor") ? true : undefined,
    }, 1);
  }

  return (
    <details className="rounded-[var(--radius-lg)] border border-rule bg-paper-raised px-5 py-4">
      <summary className="cursor-pointer font-medium text-ink">Search Dice</summary>
      <p className="mt-2 text-sm text-ink-soft">Search terms and filters are sent to Dice.</p>
      <form onSubmit={submit} className="mt-4 grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-3">
        <label>
          Job title or keyword
          <input className={field} name="keyword" required maxLength={150} placeholder="Data engineer" />
        </label>
        <label>
          Location
          <input className={field} name="location" maxLength={150} placeholder="San Jose, CA" />
        </label>
        <label>
          Workplace
          <select className={field} name="workplace">
            <option value="">Any workplace</option>
            <option value="Remote">Remote</option>
            <option value="Hybrid">Hybrid</option>
            <option value="On-Site">On-site</option>
          </select>
        </label>
        <label>
          Employment type
          <select className={field} name="employment">
            <option value="">Any employment type</option>
            <option value="FULLTIME">Full-time</option>
            <option value="CONTRACTS">Contract</option>
            <option value="PARTTIME">Part-time</option>
            <option value="THIRD_PARTY">Third party</option>
          </select>
        </label>
        <label>
          Posted within
          <select className={field} name="posted_date">
            <option value="">Any time</option>
            <option value="ONE">1 day</option>
            <option value="THREE">3 days</option>
            <option value="SEVEN">7 days</option>
          </select>
        </label>
        <label className="flex items-center gap-2 self-end pb-2">
          <input type="checkbox" name="willing_to_sponsor" />
          Willing to sponsor only
        </label>
        <button type="submit" className={`${button} justify-self-start`} disabled={pending}>
          Search Dice
        </button>
      </form>

      {error && <p className="mt-4 text-sm text-stop" role="alert">{error}</p>}
      <div className="mt-4" aria-busy={pending}>
        {pending && <p className="text-sm text-ink-soft" role="status">Searching Dice…</p>}
        {search && (
          <>
            <p className="text-sm text-ink-soft" role="status">
              {search.results.jobs.length === 0
                ? "No Dice jobs found on this page."
                : `${search.results.total?.toLocaleString() ?? search.results.jobs.length.toLocaleString()} Dice results${search.results.total === null ? " on this page" : ""} for ${search.query.keyword}`}
            </p>
            <ul className="mt-2 divide-y divide-rule">
              {search.results.jobs.map((job) => {
                const details = [job.company, job.location, ...job.workplace_types, job.employment, job.salary]
                  .filter(Boolean).join(" · ");
                return (
                  <li key={job.id} className="flex flex-wrap items-center justify-between gap-2 py-3">
                    <div className="min-w-0 break-words">
                      <p className="font-medium text-ink">{job.title}</p>
                      {details && <p className="text-sm text-ink-soft">{details}</p>}
                      {job.posted_date && (
                        <p className="text-xs text-ink-faint">
                          Posted <time dateTime={job.posted_date}>{job.posted_date}</time>
                        </p>
                      )}
                    </div>
                    <a className="text-sm underline" href={job.apply_url ?? job.posting_url} {...APPLY_LINK}>
                      {job.apply_url ? "Open application" : "View on Dice"}
                    </a>
                  </li>
                );
              })}
            </ul>
            {(search.results.page > 1 || search.results.has_more) && (
              <div className="mt-3 flex items-center gap-3 text-sm">
                <button type="button" className={button} disabled={pending || search.results.page <= 1}
                  onClick={() => void run(search.query, search.results.page - 1)}>Previous</button>
                <span>Page {search.results.page}</span>
                <button type="button" className={button} disabled={pending || !search.results.has_more}
                  onClick={() => void run(search.query, search.results.page + 1)}>Next</button>
              </div>
            )}
          </>
        )}
      </div>
    </details>
  );
}
