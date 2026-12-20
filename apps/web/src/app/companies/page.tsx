"use client";

import { useEffect, useState, type FormEvent } from "react";
import { api, type CompanyCareers, type CompanyList } from "@/lib/api";

const MAX_ERROR_CHARS = 300;

/** Tags removed until none are left, then any stray angle bracket, so no markup survives. */
function stripMarkup(text: string): string {
  let current = text;
  let previous: string;
  do {
    previous = current;
    current = current.replace(/<[^<>]*>/g, "");
  } while (current !== previous);
  return current.replace(/[<>]/g, "");
}

function message(error: unknown, fallback = "The request failed. Try again.") {
  const detail = error instanceof Error ? error.message : error;
  const plainText = typeof detail === "string" ? stripMarkup(detail).trim() : "";
  return plainText.slice(0, MAX_ERROR_CHARS) || fallback;
}

function CompanyEditor({ id }: { id: string }) {
  const [company, setCompany] = useState<CompanyCareers | null>(null);
  const [candidate, setCandidate] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const pending = company?.correction?.status === "pending";

  useEffect(() => {
    const controller = new AbortController();
    api.companyCareers(id, controller.signal).then(setCompany, (err: unknown) => {
      if (!controller.signal.aborted) setError(message(err));
    });
    return () => controller.abort();
  }, [id]);

  useEffect(() => {
    if (!pending) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      try {
        const current = await api.companyCareers(id, controller.signal);
        if (controller.signal.aborted) return;
        setError("");
        setCompany(current);
        if (current.correction?.status !== "pending") return;
      } catch (err) {
        if (controller.signal.aborted) return;
        setError(message(err));
      }
      timer = setTimeout(refresh, 2500);
    };
    timer = setTimeout(refresh, 2500);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [id, pending]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending || saving) return;
    setSaving(true);
    setError("");
    try {
      setCompany(await api.submitCareersUrl(id, candidate.trim()));
      setCandidate("");
    } catch (err) {
      setError(message(err));
    } finally {
      setSaving(false);
    }
  }

  const active = company?.careers_url;
  return (
    <section className="space-y-4" aria-labelledby={company ? "company-editor-heading" : undefined}>
      {error && <p role="alert" className="break-words">{error}</p>}
      {company ? (
        <>
          <h2 id="company-editor-heading" className="text-xl font-semibold">{company.name}</h2>
          <p>
            Active careers URL{" "}
            {active && /^https?:\/\//i.test(active) ? (
              <a className="break-all underline" href={active}>{active}</a>
            ) : (active || "None")}
          </p>
          {company.correction && (
            <div aria-live="polite" className="space-y-2">
              <p className="break-all">Proposed careers URL {company.correction.candidate_url}</p>
              {pending && <p id="company-verification-pending">Verification pending</p>}
              {company.correction.status === "verified" && <p>Careers link verified</p>}
            </div>
          )}
          {company.correction?.status === "failed" && (
            <p role="alert" className="break-words">
              {message(company.correction.error?.message, "Verification failed. Try another link.")}
            </p>
          )}
          <form className="flex flex-wrap items-end gap-2" onSubmit={submit}>
            <label className="flex flex-1 flex-col gap-1">
              New careers URL
              <input
                className="w-full rounded border bg-transparent px-3 py-2"
                type="url"
                required
                maxLength={2083}
                disabled={pending || saving}
                aria-describedby={pending ? "company-verification-pending" : undefined}
                value={candidate}
                onChange={(event) => setCandidate(event.target.value)}
              />
            </label>
            <button className="rounded border px-3 py-2 disabled:opacity-50" disabled={pending || saving}>
              Verify link
            </button>
          </form>
        </>
      ) : !error && <p role="status">Loading company…</p>}
    </section>
  );
}

export default function CompaniesPage() {
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState({ q: "", offset: 0 });
  const [page, setPage] = useState<CompanyList | null>(null);
  // A query parameter keeps the selected company available after reload.
  const [selected, setSelected] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    const restore = () => setSelected(new URL(window.location.href).searchParams.get("company") ?? "");
    restore();
    window.addEventListener("popstate", restore);
    return () => window.removeEventListener("popstate", restore);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    api.companies(search.q, search.offset, controller.signal).then(
      (result) => {
        if (!controller.signal.aborted) setPage(result);
      },
      (err: unknown) => {
        if (!controller.signal.aborted) setError(message(err));
      },
    );
    return () => controller.abort();
  }, [search]);

  function pick(id: string) {
    const url = new URL(window.location.href);
    url.searchParams.set("company", id);
    window.history.pushState(null, "", url);
    setSelected(id);
  }

  function find(q: string, offset: number) {
    setPage(null);
    setError("");
    setSearch({ q, offset });
  }

  return (
    <div className="mx-auto max-w-5xl space-y-6 px-4 py-8">
      <h1 className="text-2xl font-semibold">Companies</h1>
      <div className="grid gap-8 md:grid-cols-2">
        <section className="space-y-3" aria-label="Company search">
          <form className="flex items-end gap-2" onSubmit={(event) => {
            event.preventDefault();
            find(query.trim(), 0);
          }}>
            <label className="flex flex-1 flex-col gap-1">
              Company name
              <input className="rounded border bg-transparent px-3 py-2" value={query} onChange={(event) => setQuery(event.target.value)} />
            </label>
            <button className="rounded border px-3 py-2">Search</button>
          </form>
          {error && <p role="alert" className="break-words">{error}</p>}
          {!page && !error && <p role="status">Loading companies…</p>}
          {page?.items.length === 0 && <p>No matching companies.</p>}
          <ul className="divide-y">
            {page?.items.map((item) => (
              <li key={item.id}>
                <button className="w-full px-2 py-2 text-left aria-pressed:font-semibold" type="button" aria-pressed={item.id === selected} onClick={() => pick(item.id)}>
                  {item.name}{item.domain ? ` · ${item.domain}` : ` · ${item.id}`}
                </button>
              </li>
            ))}
          </ul>
          <div className="flex gap-2">
            {search.offset > 0 && <button type="button" className="rounded border px-3 py-2" aria-label="Previous page of companies" onClick={() => find(search.q, Math.max(0, search.offset - 25))}>Previous</button>}
            {page?.next_offset != null && <button type="button" className="rounded border px-3 py-2" aria-label="Next page of companies" onClick={() => find(search.q, page.next_offset!)}>Next</button>}
          </div>
        </section>
        {selected && <CompanyEditor key={selected} id={selected} />}
      </div>
    </div>
  );
}
