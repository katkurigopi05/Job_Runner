"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  INTERVIEW_TYPE_LABELS,
  SESSION_STATE_LABELS,
  deleteSession,
  formatClock,
  listSessions,
  type SessionState,
  type SessionSummary,
} from "@/lib/interview-live";
import { deskDateTime } from "@/lib/text";

const STATE_VARIANT: Record<SessionState, "go" | "attn" | "wait" | "default"> = {
  created: "default",
  active: "attn",
  paused: "wait",
  completed: "go",
};

export function InterviewHistoryList() {
  const [items, setItems] = useState<SessionSummary[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [loadingMore, setLoadingMore] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const loadInitial = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const page = await listSessions({ limit: 20 });
      setItems(page.items);
      setNextCursor(page.next_cursor);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load past sessions.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadInitial();
  }, [loadInitial]);

  async function handleLoadMore() {
    if (!nextCursor || loadingMore) return;
    setLoadingMore(true);
    setError(null);
    try {
      const page = await listSessions({ limit: 20, cursor: nextCursor });
      setItems((prev) => {
        const seen = new Set(prev.map((item) => item.id));
        return [...prev, ...page.items.filter((item) => !seen.has(item.id))];
      });
      setNextCursor(page.next_cursor);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load more sessions.");
    } finally {
      setLoadingMore(false);
    }
  }

  async function handleConfirmDelete(id: string) {
    setDeletingId(id);
    setError(null);
    try {
      await deleteSession(id);
      setItems((prev) => prev.filter((item) => item.id !== id));
      setConfirmId(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not delete session.");
    } finally {
      setDeletingId(null);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-ink-soft">
          Saved sessions include transcripts, delivery metrics and notes — never raw audio or video.
        </p>
        <Link
          href="/interview/live"
          className="primary-action text-xs"
        >
          New mock interview
        </Link>
      </div>

      {error ? (
        <p role="alert" className="aside aside-stop py-1 text-sm text-stop">
          {error}
        </p>
      ) : null}

      <section className="desk-card space-y-4">
        {loading ? (
          <p role="status" className="text-sm text-ink-soft">
            Loading interview history…
          </p>
        ) : items.length === 0 ? (
          <div className="space-y-3 py-4">
            <p className="text-sm text-ink-soft">
              No mock interview sessions saved yet. Start a live session to see transcripts and
              delivery reports here.
            </p>
            <Link
              href="/interview/live"
              className="inline-flex items-center rounded-xl border border-rule bg-paper px-3.5 py-2 text-xs font-medium text-ink hover:border-ink-faint"
            >
              Start your first mock interview
            </Link>
          </div>
        ) : (
          <div className="divide-y divide-rule">
            {items.map((item) => {
              const openLabel =
                item.state === "completed"
                  ? "View report"
                  : item.state === "paused" || item.state === "active"
                    ? "Resume"
                    : "Open";
              const confirming = confirmId === item.id;
              const deleting = deletingId === item.id;

              return (
                <article
                  key={item.id}
                  className="flex flex-wrap items-center justify-between gap-4 py-4 first:pt-0 last:pb-0"
                >
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant={STATE_VARIANT[item.state]}>
                        {SESSION_STATE_LABELS[item.state]}
                      </Badge>
                      <h2 className="text-sm font-medium text-ink">
                        {INTERVIEW_TYPE_LABELS[item.interview_type]}
                      </h2>
                      <span className="font-mono text-xs text-ink-faint">
                        {item.questions} {item.questions === 1 ? "question" : "questions"} ·{" "}
                        {item.answers} {item.answers === 1 ? "answer" : "answers"} ·{" "}
                        {formatClock(item.elapsed_s)} / {item.duration_minutes}m
                      </span>
                    </div>
                    <p className="text-xs text-ink-faint">
                      Started {deskDateTime(item.created_at)}
                      {item.finished_at ? ` · Finished ${deskDateTime(item.finished_at)}` : ""}
                    </p>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <Link
                      href={`/interview/live?session=${encodeURIComponent(item.id)}`}
                      className="inline-flex items-center rounded-xl border border-rule bg-paper px-3 py-1.5 text-xs font-medium text-ink hover:border-ink-faint hover:bg-paper-high focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/45"
                    >
                      {openLabel}
                    </Link>

                    {confirming ? (
                      <>
                        <Button
                          variant="danger"
                          size="sm"
                          disabled={deleting}
                          onClick={() => void handleConfirmDelete(item.id)}
                        >
                          {deleting ? "Deleting…" : "Confirm delete"}
                        </Button>
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={deleting}
                          onClick={() => setConfirmId(null)}
                        >
                          Cancel
                        </Button>
                      </>
                    ) : (
                      <Button
                        variant="ghost"
                        size="sm"
                        aria-label={`Delete ${INTERVIEW_TYPE_LABELS[item.interview_type]} session`}
                        onClick={() => setConfirmId(item.id)}
                      >
                        Delete
                      </Button>
                    )}
                  </div>
                </article>
              );
            })}
          </div>
        )}

        {nextCursor ? (
          <div className="border-t border-rule pt-4">
            <Button variant="secondary" disabled={loadingMore} onClick={() => void handleLoadMore()}>
              {loadingMore ? "Loading…" : "Load more sessions"}
            </Button>
          </div>
        ) : null}
      </section>
    </div>
  );
}
