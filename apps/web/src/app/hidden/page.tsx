import Link from "next/link";
import { ApiError, api, type HiddenKind } from "@/lib/api";
import { POSTING_LINK } from "@/lib/external";

export const dynamic = "force-dynamic";

const PAGE_SIZE = 50;
const reasonLabels = {
  place: "Outside your search area",
  sponsorship: "Says it cannot sponsor a visa",
  citizenship: "Limited by citizenship",
  clearance: "Needs a security clearance",
  level: "Another job level",
  experience: "Asks for more years",
  other: "Other reason",
} satisfies Record<HiddenKind, string>;

function isHiddenKind(value: unknown): value is HiddenKind {
  return typeof value === "string" && Object.hasOwn(reasonLabels, value);
}

function hiddenHref(kind: HiddenKind, itOnly: boolean, offset = 0) {
  const query = new URLSearchParams({ kind });
  if (!itOnly) query.set("it", "0");
  if (offset) query.set("offset", String(offset));
  return `/hidden?${query}`;
}

export default async function HiddenPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const params = await searchParams;
  const kind = isHiddenKind(params.kind) ? params.kind : null;
  const itOnly = params.it !== "0";
  const requestedOffset = typeof params.offset === "string" ? Number(params.offset) : 0;
  const offset = Number.isSafeInteger(requestedOffset) && requestedOffset > 0
    ? requestedOffset
    : 0;

  let content;
  try {
    const counts = (await api.hiddenCounts(itOnly))
      .filter((count) => count.total > 0)
      .sort((a, b) => b.total - a.total);
    if (counts.length === 0) {
      content = <p>Nothing is hidden.</p>;
    } else {
      const jobs = kind ? await api.hiddenPostings(kind, itOnly, PAGE_SIZE + 1, offset) : [];
      content = (
        <div className="grid gap-8 md:grid-cols-2">
          <ul className="divide-y" aria-label="Hidden job reasons">
            {counts.map((count) => (
              <li key={count.kind}>
                <Link
                  href={hiddenHref(count.kind, itOnly)}
                  aria-current={kind === count.kind ? "true" : undefined}
                  className="flex items-baseline justify-between gap-4 px-2 py-2 aria-current:font-semibold"
                >
                  <span>
                    <span className="underline">{reasonLabels[count.kind]}</span>
                    <span className="block text-sm font-normal text-ink-soft">
                      {count.only} hidden only for this
                    </span>
                  </span>
                  <span>{count.total}</span>
                </Link>
              </li>
            ))}
          </ul>
          {kind && (
            <section className="space-y-3" aria-labelledby="hidden-kind-heading">
              <h2 id="hidden-kind-heading" className="text-xl font-semibold">
                {reasonLabels[kind]}
              </h2>
              <form action="/hidden" method="get">
                <input type="hidden" name="kind" value={kind} />
                <button
                  type="submit"
                  role="switch"
                  aria-checked={itOnly}
                  name="it"
                  value={itOnly ? "0" : "1"}
                  className="flex items-center gap-2 rounded border px-3 py-2"
                >
                  IT jobs only
                  <span aria-hidden="true" className="text-sm text-ink-soft">
                    {itOnly ? "On" : "Off"}
                  </span>
                </button>
              </form>
              {jobs.length === 0 && <p>No jobs on this page.</p>}
              <ul className="divide-y">
                {jobs.slice(0, PAGE_SIZE).map((job, index) => (
                  <li key={`${job.url}-${index}`} className="space-y-1 px-2 py-2">
                    <a href={job.url} {...POSTING_LINK} className="underline">
                      {job.title ?? "View posting"}
                    </a>
                    {job.company && <p className="text-sm text-ink-soft">{job.company}</p>}
                    {job.place && <p className="text-sm text-ink-soft">{job.place}</p>}
                    <ul className="text-sm text-ink-soft" aria-label="Reasons">
                      {job.reason_kinds.map((reason) => <li key={reason}>{reasonLabels[reason]}</li>)}
                    </ul>
                  </li>
                ))}
              </ul>
              {(offset > 0 || jobs.length > PAGE_SIZE) && (
                <nav className="flex gap-2" aria-label="Pages of hidden jobs">
                  {offset > 0 && (
                    <Link className="rounded border px-3 py-2" href={hiddenHref(kind, itOnly, Math.max(0, offset - PAGE_SIZE))}>
                      Previous
                    </Link>
                  )}
                  {jobs.length > PAGE_SIZE && (
                    <Link className="rounded border px-3 py-2" href={hiddenHref(kind, itOnly, offset + PAGE_SIZE)}>
                      Next
                    </Link>
                  )}
                </nav>
              )}
            </section>
          )}
        </div>
      );
    }
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    content = <p role="alert" className="break-words">{error.message}</p>;
  }

  return (
    <div className="mx-auto max-w-5xl space-y-6 px-4 py-8">
      <header className="space-y-2">
        <h1 className="text-2xl font-semibold">Hidden jobs</h1>
        <p className="text-ink-soft">Jobs your filters keep out of Matches.</p>
      </header>
      {content}
    </div>
  );
}
