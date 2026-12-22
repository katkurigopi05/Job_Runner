import Link from "next/link";
import { CalendarPanel } from "./calendar-panel";
import { TrackerTable } from "./tracker-table";
import {
  API_BASE,
  ApiError,
  api,
  type Application,
  type Classification,
  type InboundMessage,
  type Match,
  type UpcomingTask,
} from "@/lib/api";
import { ErrorPanel } from "@/components/error-panel";
import { RefreshButton } from "@/components/refresh-button";

export const dynamic = "force-dynamic";

/* The board is keyed on *outcome*, not status. Status is our side of the work
   and stops moving at `submitted`; outcome is what the employer said back, and
   it is the only column that answers "how is the search going".

   **These keys are `core.enums.Outcome` values, and two of them were not.**
   `rejection` and `info_request` are `Classification` values — what an inbound
   *email* is — while the API returns `rejected` and `info_requested` on the
   application. Neither column could ever match, and `assessment`,
   `acknowledged` and `awaiting` had no column at all.

   The board did not look broken, which is the whole problem: `columnFor`
   returned a non-null key, so `tracked.length` was 2 and the empty state did
   not render either. Two rejections in the database produced a page with a
   heading, a paragraph and nothing else. Found by screenshotting it.

   `tests/test_tracker_columns.py` now reads both this file and the enum, so
   the next value added to `Outcome` cannot silently fall through. */
const COLUMNS: { key: string; title: string; blurb: string; tone: string }[] = [
  {
    key: "offer",
    title: "Offer",
    blurb: "they said yes",
    tone: "bg-go",
  },
  {
    key: "interview",
    title: "Interview",
    blurb: "they want to talk",
    tone: "bg-attn",
  },
  {
    // Above info_requested for the reason §15 gives: an assessment is an
    // opportunity with a deadline, and the window closes while the tracker
    // looks calm.
    key: "assessment",
    title: "Assessment",
    blurb: "a timed exercise, usually with a deadline",
    tone: "bg-attn",
  },
  {
    key: "info_requested",
    title: "They asked something",
    blurb: "needs a reply from you",
    tone: "bg-attn",
  },
  {
    key: "acknowledged",
    title: "Acknowledged",
    blurb: "received, nothing decided",
    tone: "bg-ink-faint",
  },
  {
    key: "awaiting",
    title: "Waiting",
    blurb: "sent, nothing back yet",
    tone: "bg-ink-faint",
  },
  {
    key: "rejected",
    title: "Rejection",
    blurb: "closed",
    tone: "bg-stop",
  },
];

const CLASSIFICATION_LABEL: Record<Classification, string> = {
  interview: "interview",
  rejection: "rejection",
  offer: "offer",
  info_request: "asked something",
  assessment: "assessment",
  acknowledgement: "acknowledgement",
  otp: "verification code",
  noise: "noise",
};

/** The named columns, plus one for any outcome nothing named.
 *
 * Without this, an `Outcome` value with no column here is silently dropped —
 * the application disappears from the board while `tracked` still counts it,
 * so even the empty state does not fire. That is exactly how two rejections
 * rendered as a blank page. A column nobody styled is a much smaller problem
 * than an application nobody can see.
 */
function columnsFor(tracked: Application[]) {
  const named = new Set(COLUMNS.map((c) => c.key));
  const orphans = [...new Set(tracked.map(columnFor))]
    .filter((key): key is string => key !== null && !named.has(key))
    .map((key) => ({
      key,
      title: key.replace(/_/g, " "),
      blurb: "no column defined for this outcome yet",
      tone: "bg-ink-faint",
    }));
  return [...COLUMNS, ...orphans];
}

function columnFor(application: Application): string | null {
  if (application.outcome) return application.outcome;
  // Sent and silent is its own state, and the most common one. It uses the
  // `awaiting` key rather than a synthetic one so there is a single Waiting
  // column whether the state was recorded by the inbox or inferred here.
  return application.status === "submitted" ? "awaiting" : null;
}

/**
 * Tasks with no date first, the rest in the order they came (soonest first).
 * One nobody has dated yet may be sooner than everything else on the list,
 * and it is the one a calendar will never remind anyone of.
 */
function byDateKnown(tasks: UpcomingTask[]): UpcomingTask[] {
  return [...tasks.filter((task) => !task.due_at), ...tasks.filter((task) => task.due_at)];
}

export default async function TrackerPage() {
  let applications: Application[];
  let messages: InboundMessage[];
  let unrouted: InboundMessage[];
  let upcoming: UpcomingTask[];
  let matches: Match[];
  try {
    [applications, messages, unrouted, upcoming, matches] = await Promise.all([
      api.applications(),
      api.inbox(),
      api.unrouted(),
      api.upcomingTasks(14),
      api.matches(true).catch(() => []),
    ]);
  } catch (error) {
    if (error instanceof ApiError) return <ErrorPanel error={error} />;
    throw error;
  }

  const latestFor = new Map<string, InboundMessage>();
  for (const message of messages) {
    if (!message.application_id) continue;
    const held = latestFor.get(message.application_id);
    if (!held || message.at > held.at) latestFor.set(message.application_id, message);
  }

  const tracked = applications.filter((a) => columnFor(a) !== null);

  return (
    <div className="space-y-12">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-display leading-[1.05] tracking-tight">Tracker</h1>
          <p className="mt-3 max-w-prose text-ink-soft">
            What came back. Grouped by what the employer said, not by what we did — an application
            stays <span className="text-sm">submitted</span> whether the answer is an offer
            or silence.
          </p>
        </div>
        <RefreshButton />
      </header>

      {/* Deadlines first: an interview or assessment window closes while the
          board below still looks calm. */}
      <section aria-labelledby="upcoming" className="space-y-3">
        <div className="flex flex-wrap items-baseline justify-between gap-3 border-b border-rule pb-3">
          <h2 id="upcoming" className="text-xl">
            Next two weeks
          </h2>
          <a
            href={`${API_BASE}/tasks.ics`}
            className="text-xs text-ink-soft underline-offset-4 hover:underline"
          >
            all dated tasks (.ics)
          </a>
        </div>
        {upcoming.length === 0 ? (
          <p className="text-sm text-ink-faint">
            No interviews, assessments or follow-ups due. Add them on an application.
          </p>
        ) : (
          <ul className="divide-y divide-rule">
            {byDateKnown(upcoming).map((task) => (
              <li key={task.id} className="flex flex-wrap items-baseline gap-x-4 gap-y-1 py-3">
                <span
                  className={`font-mono text-xs tabular-nums ${
                    task.overdue ? "text-stop" : task.due_at ? "text-ink-soft" : "text-attn"
                  }`}
                >
                  {task.overdue ? "overdue · " : ""}
                  {task.due_at ? new Date(task.due_at).toLocaleString("en-US") : "no date yet"}
                </span>
                <span className="text-label text-ink-soft">
                  {task.kind.replace("_", " ")}
                </span>
                <Link
                  href={`/applications/${task.application_id}`}
                  className="min-w-0 flex-1 truncate text-sm underline-offset-4 hover:underline"
                >
                  {task.title}
                </Link>
              </li>
            ))}
          </ul>
        )}
      </section>

      <CalendarPanel />

      {tracked.length > 0 ? <TrackerTable applications={tracked} matches={matches} /> : null}

      {tracked.length === 0 ? (
        <p className="border border-dashed border-rule px-6 py-16 text-center text-sm text-ink-faint">
          nothing submitted yet
        </p>
      ) : (
        <div className="space-y-10">
          {columnsFor(tracked).map((column) => {
            const rows = tracked.filter((a) => columnFor(a) === column.key);
            if (rows.length === 0) return null;
            return (
              <section key={column.key} aria-labelledby={`col-${column.key}`}>
                <div className="flex flex-wrap items-baseline gap-4 border-b border-rule pb-3">
                  <h2 id={`col-${column.key}`} className="text-xl">
                    {column.title}
                  </h2>
                  <span className="text-xs text-ink-faint">{column.blurb}</span>
                  <span className="ml-auto font-mono text-sm tabular-nums text-ink-soft">
                    {(rows.length).toLocaleString("en-US")}
                  </span>
                </div>
                <ul className="divide-y divide-rule">
                  {rows.map((application) => {
                    const latest = latestFor.get(application.id);
                    return (
                      <li key={application.id} className="py-4">
                        <div className="flex flex-wrap items-center gap-4">
                          <Link
                            href={`/applications/${application.id}`}
                            className="min-w-0 flex-1 truncate underline-offset-4 hover:underline"
                          >
                            {application.url}
                          </Link>
                          <span
                            className="inline-flex items-center gap-2 text-label text-ink-soft"
                          >
                            <span aria-hidden="true" className={`status-dot ${column.tone}`} />
                            {column.title}
                          </span>
                        </div>
                        {latest ? (
                          <div className="mt-3 border-l border-rule pl-4">
                            <p className="text-xs text-ink-faint">
                              {latest.from_addr} · {new Date(latest.at).toLocaleDateString()}
                              {latest.classification
                                ? ` · read as ${CLASSIFICATION_LABEL[latest.classification]}`
                                : null}
                            </p>
                            {/* An inferred link is a guess — it is why this
                                message did not move the application's
                                outcome, and the owner should be able to see
                                that rather than wonder. */}
                            {latest.link_method === "inferred" ? (
                              <p className="mt-1 text-xs text-attn">
                                matched to this application by sender and content, not by
                                our reply address — check it belongs here. Nothing was
                                recorded against the application on this basis.
                              </p>
                            ) : null}
                            {/* Their words, not a summary of them. The
                                classification above is a guess, and this is
                                what you check it against. */}
                            {latest.subject ? (
                              <p className="mt-1">{latest.subject}</p>
                            ) : null}
                            {latest.body ? (
                              <p className="mt-1 line-clamp-3 text-sm text-ink-soft">
                                {latest.body}
                              </p>
                            ) : null}
                          </div>
                        ) : null}
                      </li>
                    );
                  })}
                </ul>
              </section>
            );
          })}
        </div>
      )}

      {unrouted.length > 0 ? (
        <section aria-labelledby="unrouted">
          <div className="flex flex-wrap items-baseline gap-4 border-b border-rule pb-3">
            <h2 id="unrouted" className="text-xl">
              Matched nothing
            </h2>
            <span className="text-xs text-ink-faint">
              arrived, but no application claimed them
            </span>
            <span className="ml-auto font-mono text-sm tabular-nums text-ink-soft">
              {(unrouted.length).toLocaleString("en-US")}
            </span>
          </div>
          <p className="mt-3 max-w-prose text-sm text-ink-soft">
            Either a recruiter wrote from an address the alias could not be read from, or alias
            matching has a bug. Worth a look either way — nothing else surfaces these.
          </p>
          <ul className="mt-4 divide-y divide-rule">
            {unrouted.map((message) => (
              <li key={message.id} className="py-3">
                <p className="text-xs text-ink-faint">
                  {message.from_addr} · {new Date(message.at).toLocaleDateString()}
                </p>
                {message.subject ? <p className="mt-1">{message.subject}</p> : null}
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
