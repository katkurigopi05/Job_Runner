"use client";

import { useCallback, useEffect, useState } from "react";
import { SKIP_REASONS, type Decision, type Match } from "@/lib/api";
import { UndoDecision } from "@/app/matches/undo-decision";
import { recordDecision } from "@/app/swipe/actions";
import { EligibilityNote } from "@/components/eligibility-note";
import { POSTING_LINK } from "@/lib/external";

/**
 * One posting at a time, kept or discarded.
 *
 * The feed exists because a ranked list of 1,853 postings is not something
 * anyone reads. It is also the only way this project gets labelled data:
 * CLAUDE.md §15 says Gate 5's "hand-labeled set of 20 postings" does not
 * exist, and every swipe here is one label produced by using the tool rather
 * than by sitting down to annotate. `/matches/calibration` reads them back.
 *
 * **A swipe never applies to anything.** Right means "worth applying to",
 * and the application is still started deliberately from the posting. §2.3
 * says nothing submits without explicit approval, and a gesture this cheap
 * must not be the thing that approves.
 */
export function SwipeDeck({ initial }: { initial: Match[] }) {
  const [queue, setQueue] = useState(initial);
  const [ranks] = useState(() => new Map(initial.map((match, i) => [match.id, i + 1])));
  const [pending, setPending] = useState<Decision | null>(null);
  const [decided, setDecided] = useState({ interested: 0, skipped: 0 });
  const [error, setError] = useState<string | null>(null);
  // A skip asks why, once, and never insists: a reason feeds the suggestions
  // on /ranking, and an unexplained skip is still a skip.
  const [choosingReason, setChoosingReason] = useState(false);
  // The job just skipped, until the next one is rated.
  const [lastSkipped, setLastSkipped] = useState<Match | null>(null);

  const current = queue[0];

  const decide = useCallback(
    async (decision: Decision, reason?: string) => {
      if (!current || pending) return;
      setChoosingReason(false);
      setPending(decision);
      setError(null);
      try {
        // A Server Action, not a browser fetch: the API refuses non-loopback
        // callers, so the request has to originate on the Next server.
        const result = await recordDecision(current.id, decision, reason, ranks.get(current.id));
        if (!result.ok) {
          setError(result.message);
          return;
        }
        setDecided((d) => ({ ...d, [decision]: d[decision] + 1 }));
        // Drop the card only once the write succeeded. Removing it first
        // would lose the verdict silently whenever the API is down, and the
        // whole point of the deck is that the verdicts accumulate.
        // By id: an undo may have put another card on top meanwhile.
        setQueue((q) => q.filter((match) => match.id !== current.id));
        setLastSkipped(decision === "skipped" ? current : null);
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : "could not save that");
      } finally {
        setPending(null);
      }
    },
    [current, pending, ranks],
  );

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (choosingReason) {
        const index = Number(event.key) - 1;
        if (index >= 0 && index < SKIP_REASONS.length) void decide("skipped", SKIP_REASONS[index].value);
        if (event.key === "Enter" || event.key === "0") void decide("skipped");
        if (event.key === "Escape") setChoosingReason(false);
        return;
      }
      if (event.key === "ArrowRight") void decide("interested");
      if (event.key === "ArrowLeft") setChoosingReason(true);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [decide, choosingReason]);

  const putBack = (match: Match) => {
    setQueue((q) => [match, ...q]);
    setDecided((d) => ({ ...d, skipped: d.skipped - 1 }));
    setLastSkipped((last) => (last?.id === match.id ? null : last));
  };
  // Not while a reason is asked for: Enter there would press Undo as well.
  const undo =
    lastSkipped && !choosingReason ? (
      <UndoDecision
        key={lastSkipped.id}
        matchId={lastSkipped.id}
        onUndone={() => putBack(lastSkipped)}
      />
    ) : null;

  if (!current) {
    return (
      <div className="rounded-[var(--radius-lg)] border border-rule bg-paper-raised p-10 text-center">
        <p className="text-2xl">Nothing left to rate</p>
        <p className="mt-3 text-sm text-ink-soft">
          {decided.interested + decided.skipped > 0
            ? `${decided.interested} kept, ${decided.skipped} skipped this session.`
            : "Run a crawl, or widen the filters on the Matches page."}
        </p>
        {undo}
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <article
        className="rounded-[var(--radius-lg)] border border-rule bg-paper-raised p-5 shadow-[var(--shadow-panel)] transition-transform"
        style={{
          transform: pending
            ? `translateX(${pending === "interested" ? "8%" : "-8%"}) rotate(${
                pending === "interested" ? "2deg" : "-2deg"
              })`
            : undefined,
        }}
      >
        <div className="flex items-start justify-between gap-6">
          <h2 className="text-2xl leading-tight">{current.title ?? "Untitled role"}</h2>
          <span
            className="shrink-0 font-mono text-xs tabular-nums text-ink-faint"
            title="Cosine similarity between this posting and your profile. Useful for ordering the feed, not as a grade out of 100."
          >
            {(Math.round(current.score * 100)).toLocaleString("en-US")}% similar
          </span>
        </div>

        <div className="mt-1.5 flex flex-wrap gap-x-2 gap-y-1 text-xs text-ink-soft">
          {current.company ? <span>{current.company} ·</span> : null}
          {current.location ? <span>{current.location}</span> : null}
          {current.location && current.ats_type ? <span className="text-ink-faint">·</span> : null}
          {current.ats_type ? <span >{current.ats_type}</span> : null}
        </div>

        {/* Shown before the keep/skip, not after: a citizens-only posting is a
            thing to know while rating it, and the rating is what feeds the
            threshold. Rendered even when the posting said nothing, because a
            line that appears only for restricted roles teaches the reader that
            its absence means "fine". */}
        <EligibilityNote eligibility={current.eligibility} />

        {/* The reasoning travels with the number. A score you cannot argue
            with is one you end up ignoring. */}
        {current.matched_terms?.length ? (
          <div className="mt-6">
            <div className="text-label text-ink-soft">Matched</div>
            <div className="mt-2 flex flex-wrap gap-2">
              {current.matched_terms.slice(0, 12).map((term) => (
                <span key={term} className="rounded-full border border-go/40 px-3 py-1 text-xs text-go">
                  {term}
                </span>
              ))}
            </div>
          </div>
        ) : null}

        {current.missing_terms?.length ? (
          <div className="mt-5">
            <div className="text-label text-ink-soft">
              Asked for, not on your résumé
            </div>
            <div className="mt-2 flex flex-wrap gap-2">
              {current.missing_terms.slice(0, 10).map((term) => (
                <span
                  key={term}
                  className="rounded-full border border-rule px-3 py-1 text-xs text-ink-soft"
                >
                  {term}
                </span>
              ))}
            </div>
          </div>
        ) : null}

        <a
          href={current.url}
          {...POSTING_LINK}
          className="mt-7 inline-block text-xs text-ink-soft underline decoration-rule underline-offset-4 hover:text-ink"
        >
          read the posting ↗
        </a>
      </article>

      {undo}
      {error ? <p className="text-xs text-stop">{error}</p> : null}

      <div className="flex items-center gap-4">
        <button
          type="button"
          onClick={() => setChoosingReason(true)}
          disabled={pending !== null}
          className="flex-1 rounded-[var(--radius)] border border-rule px-6 py-4 text-sm text-ink-soft transition-colors hover:border-stop hover:text-stop disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-stop"
        >
          ← skip
        </button>
        <button
          type="button"
          onClick={() => void decide("interested")}
          disabled={pending !== null}
          className="flex-1 rounded-[var(--radius)] border border-go bg-go/10 px-6 py-4 text-sm text-go transition-colors hover:bg-go hover:text-on-accent disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-go"
        >
          Worth applying to →
        </button>
      </div>

      {choosingReason ? (
        <div
          role="group"
          aria-label="Why skip?"
          className="rounded-[var(--radius)] border border-rule bg-paper-raised p-4"
        >
          <p className="text-label text-ink-soft">why skip? (optional)</p>
          <div className="mt-3 flex flex-wrap gap-2">
            {SKIP_REASONS.map((reason, index) => (
              <button
                key={reason.value}
                type="button"
                onClick={() => void decide("skipped", reason.value)}
                className="rounded-full border border-rule px-3 py-1 text-xs text-ink-soft transition-colors hover:border-stop hover:text-stop"
              >
                <span className="mr-1 text-ink-faint">{(index + 1).toLocaleString("en-US")}</span>
                {reason.label}
              </button>
            ))}
            <button
              type="button"
              onClick={() => void decide("skipped")}
              className="rounded-full border border-dashed border-rule px-3 py-1 text-xs text-ink-faint hover:text-ink"
            >
              No reason
            </button>
          </div>
        </div>
      ) : null}

      <div className="flex justify-between text-xs text-ink-faint">
        <span>{choosingReason ? "1–9 reason · enter none · esc back" : "← → to decide"}</span>
        <span>
          {(decided.interested).toLocaleString("en-US")} kept · {(decided.skipped).toLocaleString("en-US")} skipped · {(queue.length).toLocaleString("en-US")} left
        </span>
      </div>
    </div>
  );
}
