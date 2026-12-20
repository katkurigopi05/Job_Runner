"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { ApiError, request } from "@/lib/api";
import { APPLY_LINK } from "@/lib/external";

import { diceImportRequest, type DiceQuery } from "./dice-import-request";

type DiceResults = {
  result_set_id: string;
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

type DiceImportResult = {
  created: number;
  already_imported: number;
  matched_existing: number;
};

const field = "mt-1 block w-full rounded-[var(--radius)] border border-rule bg-paper px-3 py-2 text-sm text-ink";
const button = "rounded-[var(--radius)] border border-rule px-3 py-2 text-sm font-medium hover:bg-paper disabled:opacity-50";

export function DiceSearch() {
  const router = useRouter();
  const [selected, setSelected] = useState<string[]>([]);
  const [importing, setImporting] = useState(false);
  const [importResult, setImportResult] = useState<DiceImportResult | null>(null);
  const [search, setSearch] = useState<{ query: DiceQuery; results: DiceResults } | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(query: DiceQuery, page: number) {
    if (pending || importing) return;
    setPending(true);
    setError(null);
    try {
      const results = await request<DiceResults>("/postings/dice/search", {
        method: "POST",
        body: JSON.stringify({ ...query, page }),
      });
      setSearch({ query, results });
      setSelected([]);
      setImportResult(null);
    } catch (err) {
      setError(err instanceof ApiError && err.code === "invalid_request"
        ? "Check your search terms and filters."
        : err instanceof ApiError && err.code === "rate_limited"
          ? "Dice is rate limited. Wait a moment and try again."
          : "Dice search is unavailable. Try again in a moment.");
    } finally {
      setPending(false);
    }
  }

  async function importJobs(mode: "selection" | "search") {
    if (!search || pending || importing || (mode === "selection" && selected.length === 0)) return;
    const body = diceImportRequest(mode, search.query, search.results, selected);
    setImporting(true);
    setError(null);
    setImportResult(null);
    try {
      const result = await request<DiceImportResult>("/postings/dice/import", {
        method: "POST",
        body: JSON.stringify(body),
      });
      setImportResult(result);
      setSelected([]);
      router.refresh();
    } catch (err) {
      setError(err instanceof ApiError && err.code === "not_found"
        ? "These Dice results expired. Search again to import them."
        : err instanceof ApiError && err.code === "rate_limited"
          ? "Dice is rate limited. Wait a moment and try again."
          : "Dice import failed. Try again in a moment.");
    } finally {
      setImporting(false);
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
      <p className="mt-2 text-sm text-ink-soft">Dice receives your keyword and location. Other filters are applied locally.</p>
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
        <button type="submit" className={`${button} justify-self-start`} disabled={pending || importing}>
          Search Dice
        </button>
      </form>

      {error && <p className="mt-4 text-sm text-stop" role="alert">{error}</p>}
      <div className="mt-4" aria-busy={pending || importing}>
        {pending && <p className="text-sm text-ink-soft" role="status">Searching Dice…</p>}
        {importing && <p className="text-sm text-ink-soft" role="status">Importing Dice jobs…</p>}
        {importResult && (
          <p className="text-sm text-ink-soft" role="status">
            {importResult.created} queued for scoring · {importResult.already_imported} already imported · {importResult.matched_existing} linked to existing postings
          </p>
        )}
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
                      <label className="flex items-center gap-2 font-medium text-ink">
                        <input
                          type="checkbox"
                          checked={selected.includes(job.id)}
                          disabled={pending || importing}
                          onChange={(event) => {
                            const checked = event.target.checked;
                            setSelected((ids) => checked ? [...ids, job.id] : ids.filter((id) => id !== job.id));
                          }}
                        />
                        {job.title}
                      </label>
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
            <div className="mt-3 flex flex-wrap gap-3">
              <button type="button" className={button} disabled={pending || importing || selected.length === 0}
                onClick={() => void importJobs("selection")}>Import selected</button>
              <button type="button" className={button} disabled={pending || importing}
                onClick={() => void importJobs("search")}>Search and import page {search.results.page}</button>
            </div>
            {(search.results.page > 1 || search.results.has_more) && (
              <div className="mt-3 flex items-center gap-3 text-sm">
                <button type="button" className={button} disabled={pending || importing || search.results.page <= 1}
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
