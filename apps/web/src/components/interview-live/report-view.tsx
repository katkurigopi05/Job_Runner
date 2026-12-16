"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DEFAULT_REVIEW_DISCLOSURE,
  INTERVIEW_TYPE_LABELS,
  InterviewLiveApiError,
  NOTE_SOURCE_LABELS,
  NOTE_STATUS_LABELS,
  VOLUME_LABELS,
  formatClock,
  hasModelReviewNotes,
  partitionQuestionNotes,
  requestSessionReview,
  type DeliveryMetrics,
  type EvaluationNote,
  type Readiness,
  type SessionReport,
  type SessionView,
} from "@/lib/interview-live";

const STATUS_VARIANT: Record<EvaluationNote["status"], "go" | "attn" | "stop" | "wait"> = {
  pass: "go",
  warn: "attn",
  flag: "stop",
  not_measured: "wait",
};

function MetricsRow({ metrics }: { metrics: DeliveryMetrics }) {
  const fillerEntries = Object.entries(metrics.fillers).filter(([, count]) => count > 0);
  return (
    <dl className="grid gap-3 sm:grid-cols-4">
      <div>
        <dt className="text-xs text-ink-faint">Speaking pace</dt>
        <dd className="mt-0.5 font-mono text-sm text-ink">
          {metrics.words_per_minute !== null
            ? `${Math.round(metrics.words_per_minute)} wpm`
            : "Not measured"}
        </dd>
      </div>
      <div>
        <dt className="text-xs text-ink-faint">Words / Duration</dt>
        <dd className="mt-0.5 font-mono text-sm text-ink">
          {metrics.words} words · {formatClock(metrics.duration_s)}
        </dd>
      </div>
      <div>
        <dt className="text-xs text-ink-faint">Fillers</dt>
        <dd className="mt-0.5 font-mono text-sm text-ink">
          {metrics.filler_count}
          {fillerEntries.length > 0 ? (
            <span className="ml-1.5 text-xs text-ink-faint">
              ({fillerEntries.map(([word, count]) => `${word}: ${count}`).join(", ")})
            </span>
          ) : null}
        </dd>
      </div>
      <div>
        <dt className="text-xs text-ink-faint">Long pauses & volume</dt>
        <dd className="mt-0.5 font-mono text-sm text-ink">
          {metrics.long_pauses}
          {metrics.longest_pause_s !== null ? ` (max ${metrics.longest_pause_s.toFixed(1)}s)` : ""}
          {metrics.volume ? ` · ${VOLUME_LABELS[metrics.volume] ?? metrics.volume}` : ""}
        </dd>
      </div>
      {metrics.repeated_phrases.length > 0 ? (
        <div className="sm:col-span-4">
          <dt className="text-xs text-ink-faint">Repeated phrases</dt>
          <dd className="mt-1 flex flex-wrap gap-1.5">
            {metrics.repeated_phrases.map((phrase, idx) => (
              <span
                key={idx}
                className="rounded bg-paper-high px-2 py-0.5 font-mono text-xs text-ink-soft"
              >
                {phrase}
              </span>
            ))}
          </dd>
        </div>
      ) : null}
    </dl>
  );
}

export function ReportView({
  session,
  report,
  readiness = null,
  readinessLoading = false,
  loading,
  error,
  onReportUpdated,
  onRequestReview = requestSessionReview,
  onStartNew,
}: {
  session: SessionView | null;
  report: SessionReport | null;
  readiness?: Readiness | null;
  readinessLoading?: boolean;
  loading: boolean;
  error: string | null;
  onReportUpdated?: (report: SessionReport) => void;
  onRequestReview?: (sessionId: string) => Promise<SessionReport>;
  onStartNew: () => void;
}) {
  const [reviewing, setReviewing] = useState(false);
  const [reviewError, setReviewError] = useState<string | null>(null);
  const [reviewedSessionId, setReviewedSessionId] = useState<string | null>(null);
  const inFlightRef = useRef(false);
  const activeSessionIdRef = useRef<string | null>(report?.session_id ?? null);
  const mountedRef = useRef(true);

  const reportSessionId = report?.session_id ?? null;

  useEffect(() => {
    activeSessionIdRef.current = reportSessionId;
    setReviewError(null);
    setReviewedSessionId(null);
  }, [reportSessionId]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  if (loading) {
    return (
      <section className="desk-card" role="status" aria-live="polite">
        <p className="text-sm text-ink-soft">Loading session report…</p>
      </section>
    );
  }

  if (error || !report) {
    return (
      <section className="desk-card space-y-4">
        <p role="alert" className="aside aside-stop py-1 text-sm text-stop">
          {error ?? "Could not load the report for this session."}
        </p>
        <div className="flex flex-wrap gap-2">
          <Button variant="default" onClick={onStartNew}>
            Start new interview
          </Button>
          <Link
            href="/interview/history"
            className="inline-flex items-center rounded-xl border border-rule bg-paper px-3.5 py-2 text-xs font-medium text-ink-soft hover:border-ink-faint hover:text-ink"
          >
            Past sessions
          </Link>
        </div>
      </section>
    );
  }

  const reviewDisclosure = readiness
    ? (readiness.review_disclosure ?? DEFAULT_REVIEW_DISCLOSURE)
    : null;
  const hasAnswers = report.questions.some((q) => Boolean(q.answer));
  const hasModelNotes = hasModelReviewNotes(report);
  const alreadyReviewed = hasModelNotes || reviewedSessionId === report.session_id;
  const remoteAvailable = Boolean(readiness?.remote_available);
  const canReviewWithKaggle =
    Boolean(reviewDisclosure) && remoteAvailable && hasAnswers && !reviewing && !alreadyReviewed;

  async function handleReviewWithKaggle() {
    if (!report || !canReviewWithKaggle || inFlightRef.current) return;
    const targetSessionId = report.session_id;
    inFlightRef.current = true;
    setReviewing(true);
    setReviewError(null);
    try {
      const updated = await onRequestReview(targetSessionId);
      if (!mountedRef.current || activeSessionIdRef.current !== targetSessionId) return;
      setReviewedSessionId(targetSessionId);
      onReportUpdated?.(updated);
    } catch (err) {
      if (!mountedRef.current || activeSessionIdRef.current !== targetSessionId) return;
      if (err instanceof InterviewLiveApiError && err.message) {
        setReviewError(err.message);
      } else {
        setReviewError("Could not reach your Kaggle notebook. Nothing was saved.");
      }
    } finally {
      inFlightRef.current = false;
      if (mountedRef.current && activeSessionIdRef.current === targetSessionId) {
        setReviewing(false);
      }
    }
  }

  return (
    <div className="space-y-6">
      <section className="desk-card space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="go">Session complete</Badge>
              <Badge variant={report.used_remote_ai ? "attn" : "default"}>
                {report.used_remote_ai ? "Includes remote AI notes (Kaggle)" : "Local analysis only"}
              </Badge>
              {session ? (
                <span className="font-mono text-xs text-ink-faint">
                  {INTERVIEW_TYPE_LABELS[session.config.interview_type]} ·{" "}
                  {formatClock(session.elapsed_s)} / {session.config.duration_minutes}m
                </span>
              ) : null}
            </div>
            <h2 className="text-lg font-medium text-ink">Interview report</h2>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button variant="default" onClick={onStartNew}>
              New interview
            </Button>
            <Link
              href="/interview/history"
              className="inline-flex items-center rounded-xl border border-rule bg-paper px-3.5 py-2 text-xs font-medium text-ink-soft hover:border-ink-faint hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/45"
            >
              Past sessions
            </Link>
          </div>
        </div>

        <div className="border-t border-rule pt-4">
          <h3 className="mb-3 text-sm font-medium text-ink">Measured delivery totals</h3>
          {report.totals ? (
            <MetricsRow metrics={report.totals} />
          ) : (
            <p className="text-sm text-ink-soft">No answers were recorded in this session.</p>
          )}
        </div>
      </section>

      <section className="desk-card space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h3 className="text-base font-medium text-ink">Remote AI content review (Kaggle)</h3>
            <p className="mt-1 text-sm text-ink-soft">
              Optional per-session review of your finished answers for depth, relevance, and answer
              structure outlines. Nothing leaves this machine until you request it below.
            </p>
          </div>
          {alreadyReviewed ? (
            <Badge variant="go">Reviewed with Kaggle</Badge>
          ) : reviewing ? (
            <Badge variant="attn">Reviewing…</Badge>
          ) : (
            <Badge variant="default">Optional</Badge>
          )}
        </div>

        {alreadyReviewed ? (
          <p role="status" className="aside py-1 text-sm text-ink-soft">
            {hasModelNotes
              ? "Remote AI notes and structure outlines have been added to the questions below."
              : "Kaggle review completed — no additional remote notes were added for this session."}
          </p>
        ) : (
          <div className="space-y-3">
            {reviewDisclosure ? (
              <div
                id="kaggle-review-disclosure"
                className="aside aside-attn space-y-3 py-1 text-sm text-ink-soft"
              >
                <p className="text-xs font-medium text-ink">
                  Kaggle review disclosure (provider:{" "}
                  <span className="font-mono">{reviewDisclosure.provider}</span>)
                </p>
                <div className="grid gap-3 md:grid-cols-2">
                  <div>
                    <p className="text-xs font-medium text-ink">Sends</p>
                    <ul className="mt-1 list-disc space-y-1 pl-4 text-xs">
                      {reviewDisclosure.sends.map((line, index) => (
                        <li key={index}>{line}</li>
                      ))}
                    </ul>
                  </div>
                  <div>
                    <p className="text-xs font-medium text-ink">Never sends</p>
                    <ul className="mt-1 list-disc space-y-1 pl-4 text-xs">
                      {reviewDisclosure.never_sends.map((line, index) => (
                        <li key={index}>{line}</li>
                      ))}
                    </ul>
                  </div>
                </div>
              </div>
            ) : (
              <p role="status" className="text-xs text-ink-soft">
                {readinessLoading
                  ? "Loading remote AI disclosure…"
                  : "Remote AI disclosure is unavailable right now."}
              </p>
            )}

            {reviewing ? (
              <p role="status" aria-live="polite" className="aside aside-attn py-1 text-sm text-ink">
                Reviewing your answers with your Kaggle notebook…
              </p>
            ) : null}

            {reviewError ? (
              <p role="alert" className="aside aside-stop py-1 text-sm text-stop">
                {reviewError}
              </p>
            ) : null}

            {!readinessLoading && readiness && !remoteAvailable ? (
              <p className="text-xs text-ink-faint">
                Kaggle is currently {readiness.kaggle_state}. Configure your Kaggle notebook in
                Setup before requesting a remote review.
              </p>
            ) : !hasAnswers ? (
              <p className="text-xs text-ink-faint">
                Record at least one answer before requesting a Kaggle review.
              </p>
            ) : null}

            <div className="flex flex-wrap items-center gap-3">
              <Button
                variant="default"
                disabled={!canReviewWithKaggle}
                aria-describedby={reviewDisclosure ? "kaggle-review-disclosure" : undefined}
                onClick={() => void handleReviewWithKaggle()}
              >
                {reviewing ? "Reviewing with Kaggle…" : "Review with Kaggle"}
              </Button>
              <span className="text-xs text-ink-faint">
                Pressing this button sends consent for this session only.
              </span>
            </div>
          </div>
        )}
      </section>

      {report.next_steps.length > 0 ? (
        <section className="desk-card space-y-3">
          <h3 className="text-base font-medium text-ink">What to practise next</h3>
          <ul className="space-y-2.5">
            {report.next_steps.map((step, idx) => (
              <li key={idx} className="aside flex flex-wrap items-baseline gap-2 text-sm">
                <Badge variant={STATUS_VARIANT[step.status]}>
                  {NOTE_STATUS_LABELS[step.status]}
                </Badge>
                <span className="font-mono text-xs text-ink-faint">
                  {NOTE_SOURCE_LABELS[step.source]} · {step.category}
                </span>
                <span className="text-ink">{step.detail}</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <section className="desk-card space-y-4">
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-base font-medium text-ink">Question-by-question breakdown</h3>
          <span className="font-mono text-xs text-ink-faint">
            {report.questions.length} {report.questions.length === 1 ? "question" : "questions"}
          </span>
        </div>

        {report.questions.length === 0 ? (
          <p className="text-sm text-ink-soft">No questions were asked in this session.</p>
        ) : (
          <div className="space-y-5">
            {report.questions.map((item, idx) => {
              const { regularNotes, outlines } = partitionQuestionNotes(item.notes);
              return (
                <article
                  key={item.question_seq}
                  className="space-y-3 border-t border-rule pt-4 first:border-t-0 first:pt-0"
                >
                  <div className="space-y-1">
                    <p className="font-mono text-xs text-ink-faint">Question {idx + 1}</p>
                    <h4 className="text-sm font-medium text-ink">{item.question}</h4>
                  </div>

                  <div className="aside space-y-1">
                    <p className="text-xs text-ink-faint">Your answer</p>
                    <p className="whitespace-pre-wrap text-sm text-ink-soft">
                      {item.answer ?? "No answer recorded."}
                    </p>
                  </div>

                  {item.metrics ? <MetricsRow metrics={item.metrics} /> : null}

                  {regularNotes.length > 0 ? (
                    <ul className="space-y-1.5">
                      {regularNotes.map((note, noteIdx) => (
                        <li
                          key={noteIdx}
                          className="flex flex-wrap items-baseline gap-2 text-xs text-ink-soft"
                        >
                          <Badge variant={STATUS_VARIANT[note.status]}>
                            {NOTE_STATUS_LABELS[note.status]}
                          </Badge>
                          {note.source === "model" ? (
                            <>
                              <Badge variant="attn">{NOTE_SOURCE_LABELS.model}</Badge>
                              <span className="font-mono text-ink-faint">{note.category}</span>
                            </>
                          ) : (
                            <span className="font-mono text-ink-faint">
                              {NOTE_SOURCE_LABELS[note.source]} · {note.category}
                            </span>
                          )}
                          <span className="text-ink">{note.detail}</span>
                        </li>
                      ))}
                    </ul>
                  ) : null}

                  {outlines.length > 0 ? (
                    <div className="aside aside-attn space-y-1.5 py-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <h5 className="text-xs font-medium text-ink">How to structure it</h5>
                        <Badge variant="attn">{NOTE_SOURCE_LABELS.model}</Badge>
                      </div>
                      <ul className="space-y-1 text-xs text-ink">
                        {outlines.map((outline, outlineIdx) => (
                          <li key={outlineIdx} className="whitespace-pre-wrap">
                            {outline.detail}
                          </li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                </article>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
