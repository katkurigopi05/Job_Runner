"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  INTERVIEW_TYPE_LABELS,
  InterviewLiveApiError,
  NOTE_SOURCE_LABELS,
  NOTE_STATUS_LABELS,
  VOLUME_LABELS,
  fetchReviewPreview,
  formatClock,
  requestSessionReview,
  type DeliveryMetrics,
  type EvaluationNote,
  type Readiness,
  type SessionReport,
  type SessionView,
} from "@/lib/interview-live";
import {
  DEFAULT_REVIEW_DISCLOSURE,
  FLAG_REASON_LABELS,
  REVIEW_SKIP_LABELS,
  allAnswersReviewed,
  formatSendAnswersLabel,
  hasModelReviewNotes,
  initialSelectedAnswerIds,
  isPreviewItemReviewed,
  orderedApprovedAnswers,
  partitionQuestionNotes,
  submitApprovedReview,
  toggleAnswerSelection,
  type ReviewPreview,
  type ReviewRequest,
  type ReviewResult,
  type ReviewSkipReason,
} from "@/lib/interview-live-review";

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
  onFetchPreview = fetchReviewPreview,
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
  onFetchPreview?: (sessionId: string) => Promise<ReviewPreview>;
  onRequestReview?: (sessionId: string, payload: ReviewRequest) => Promise<ReviewResult>;
  onStartNew: () => void;
}) {
  const [preview, setPreview] = useState<ReviewPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [doneAnswerIds, setDoneAnswerIds] = useState<Set<string>>(() => new Set());
  const [skipReasons, setSkipReasons] = useState<Record<string, ReviewSkipReason>>({});
  const [reviewing, setReviewing] = useState(false);
  const [reviewNotice, setReviewNotice] = useState<string | null>(null);
  const [reviewError, setReviewError] = useState<string | null>(null);

  const inFlightRef = useRef(false);
  const activeSessionIdRef = useRef<string | null>(report?.session_id ?? null);
  const mountedRef = useRef(true);

  const reportSessionId = report?.session_id ?? null;

  useEffect(() => {
    activeSessionIdRef.current = reportSessionId;
    setPreview(null);
    setPreviewLoading(false);
    setPreviewError(null);
    setSelectedIds([]);
    setDoneAnswerIds(new Set());
    setSkipReasons({});
    setReviewNotice(null);
    setReviewError(null);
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

  const hasAnswers = report.questions.some((q) => Boolean(q.answer));
  const hasModelNotes = hasModelReviewNotes(report);
  const everyAnswerDone =
    allAnswersReviewed(report) ||
    (preview !== null &&
      preview.items.length > 0 &&
      preview.items.every((item) => isPreviewItemReviewed(item, report, doneAnswerIds)));
  const remoteAvailable = Boolean(readiness?.remote_available);
  const reviewDisclosure =
    preview?.disclosure ?? readiness?.review_disclosure ?? DEFAULT_REVIEW_DISCLOSURE;

  const approvedAnswers = preview
    ? orderedApprovedAnswers(preview.items, selectedIds, report, doneAnswerIds)
    : [];

  async function handleOpenPreview() {
    if (!report || previewLoading || reviewing) return;
    const targetSessionId = report.session_id;
    setPreviewLoading(true);
    setPreviewError(null);
    setReviewNotice(null);
    setReviewError(null);
    try {
      const loaded = await onFetchPreview(targetSessionId);
      if (!mountedRef.current || activeSessionIdRef.current !== targetSessionId) return;
      setPreview(loaded);
      setSkipReasons({});
      setSelectedIds(initialSelectedAnswerIds(loaded.items, report, doneAnswerIds));
    } catch (err) {
      if (!mountedRef.current || activeSessionIdRef.current !== targetSessionId) return;
      setPreviewError(
        err instanceof InterviewLiveApiError && err.message
          ? err.message
          : "Could not load the answer preview for this session.",
      );
    } finally {
      if (mountedRef.current && activeSessionIdRef.current === targetSessionId) {
        setPreviewLoading(false);
      }
    }
  }

  async function handleSendSelected() {
    if (
      !report ||
      !preview ||
      approvedAnswers.length === 0 ||
      !remoteAvailable ||
      inFlightRef.current
    ) {
      return;
    }
    const targetSessionId = report.session_id;
    inFlightRef.current = true;
    setReviewing(true);
    setReviewNotice(null);
    setReviewError(null);
    try {
      const outcome = await submitApprovedReview({
        sessionId: targetSessionId,
        approvedAnswers,
        previousItems: preview.items,
        report,
        doneIds: doneAnswerIds,
        selectedIds,
        skipReasons,
        requestReview: onRequestReview,
        fetchPreview: onFetchPreview,
      });
      if (!mountedRef.current || activeSessionIdRef.current !== targetSessionId) return;
      if (outcome.kind === "ok") {
        setDoneAnswerIds(outcome.nextDoneIds);
        setSelectedIds(outcome.nextSelectedIds);
        setSkipReasons(outcome.nextSkipReasons);
        setReviewNotice(outcome.notice);
        onReportUpdated?.(outcome.result.report);
      } else if (outcome.kind === "stale") {
        setPreview(outcome.preview);
        setSelectedIds(outcome.nextSelectedIds);
        setSkipReasons({});
        setReviewError(outcome.message);
      } else if (outcome.kind === "stale_reload_failed") {
        setPreview(null);
        setSelectedIds([]);
        setSkipReasons({});
        setReviewError(outcome.message);
      } else {
        setReviewError(outcome.message);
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
              <Badge variant={hasModelNotes || report.used_remote_ai ? "attn" : "default"}>
                {hasModelNotes
                  ? "Includes remote AI notes (Kaggle)"
                  : report.used_remote_ai
                    ? "Used remote AI (Kaggle)"
                    : "Local analysis only"}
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
              Approve each answer before anything leaves this machine. Flagged answers start
              unticked so you decide exactly what goes to your Kaggle notebook.
            </p>
          </div>
          {everyAnswerDone ? (
            <Badge variant="go">Reviewed with Kaggle</Badge>
          ) : reviewing ? (
            <Badge variant="attn">Sending…</Badge>
          ) : hasModelNotes ? (
            <Badge variant="attn">Partially reviewed</Badge>
          ) : (
            <Badge variant="default">Optional</Badge>
          )}
        </div>

        {previewError ? (
          <p role="alert" className="aside aside-stop py-1 text-sm text-stop">
            {previewError}
          </p>
        ) : null}

        {!preview && reviewError ? (
          <p role="alert" className="aside aside-stop py-1 text-sm text-stop">
            {reviewError}
          </p>
        ) : null}

        {!preview ? (
          <div className="space-y-3">
            {everyAnswerDone ? (
              <p role="status" className="aside py-1 text-sm text-ink-soft">
                All recorded answers in this session have already been reviewed with Kaggle.
              </p>
            ) : (
              <>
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
                    disabled={!hasAnswers || previewLoading || (!readinessLoading && !remoteAvailable)}
                    onClick={() => void handleOpenPreview()}
                  >
                    {previewLoading ? "Loading preview…" : "Review with Kaggle"}
                  </Button>
                  <span className="text-xs text-ink-faint">
                    Opens a local preview of every answer before anything is sent.
                  </span>
                </div>
              </>
            )}
          </div>
        ) : (
          <div className="space-y-4">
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

            {preview.items.length === 0 ? (
              <p className="text-sm text-ink-soft">
                There are no completed answers available to review in this session.
              </p>
            ) : (
              <div className="space-y-3" aria-label="Answers to approve for Kaggle review">
                {preview.items.map((item, idx) => {
                  const isDone = isPreviewItemReviewed(item, report, doneAnswerIds);
                  const isChecked = !isDone && selectedIds.includes(item.answer_id);
                  const skipReason = skipReasons[item.answer_id];
                  const flagLabel = item.flag_reason
                    ? FLAG_REASON_LABELS[item.flag_reason]
                    : "flagged for your review";
                  return (
                    <div
                      key={`${item.answer_id}:${item.revision}`}
                      data-testid={`review-preview-item-${item.answer_id}`}
                      className="rounded-xl border border-rule bg-paper p-3.5 space-y-2"
                    >
                      <label className="flex items-start gap-2.5 text-sm text-ink">
                        <input
                          type="checkbox"
                          checked={isChecked}
                          disabled={isDone || reviewing}
                          onChange={(e) =>
                            setSelectedIds((prev) =>
                              toggleAnswerSelection(prev, item.answer_id, e.target.checked),
                            )
                          }
                          className="mt-0.5 h-4 w-4 rounded border-rule accent-brand disabled:opacity-50"
                        />
                        <span className="flex flex-wrap items-center gap-2">
                          <span className="font-medium">Answer {idx + 1}</span>
                          {isDone ? (
                            <Badge variant="go">Done</Badge>
                          ) : item.flagged ? (
                            <Badge variant="attn">{flagLabel}</Badge>
                          ) : isChecked ? (
                            <Badge variant="default">Selected</Badge>
                          ) : (
                            <Badge variant="default">Unticked</Badge>
                          )}
                        </span>
                      </label>

                      {!isDone && skipReason === "no_admissible_notes" ? (
                        <p className="pl-6 text-xs text-attn-text">
                          {REVIEW_SKIP_LABELS.no_admissible_notes}
                        </p>
                      ) : null}

                      <div className="pl-6 space-y-2 text-xs">
                        <div>
                          <p className="text-ink-faint">Question</p>
                          <p className={item.question ? "whitespace-pre-wrap text-ink" : "italic text-ink-soft"}>
                            {item.question ?? "question stays on this Mac"}
                          </p>
                        </div>
                        <div>
                          <p className="text-ink-faint">
                            Exact answer text (sent as shown, with contact details masked)
                          </p>
                          <p className="whitespace-pre-wrap text-sm text-ink">{item.answer}</p>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {reviewing ? (
              <p role="status" aria-live="polite" className="aside aside-attn py-1 text-sm text-ink">
                Sending selected answers to your Kaggle notebook…
              </p>
            ) : null}

            {reviewNotice ? (
              <p role="status" aria-live="polite" className="aside py-1 text-sm text-ink-soft">
                {reviewNotice}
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
                Setup before sending.
              </p>
            ) : null}

            <div className="flex flex-wrap items-center gap-3">
              <Button
                variant="default"
                disabled={approvedAnswers.length === 0 || reviewing || !remoteAvailable}
                aria-describedby="kaggle-review-disclosure"
                onClick={() => void handleSendSelected()}
              >
                {reviewing
                  ? "Sending to Kaggle…"
                  : formatSendAnswersLabel(approvedAnswers.length)}
              </Button>
              <Button
                variant="secondary"
                disabled={reviewing}
                onClick={() => {
                  setPreview(null);
                  setReviewError(null);
                }}
              >
                Close preview
              </Button>
              {everyAnswerDone ? (
                <span className="text-xs text-go">All answers in this session are done.</span>
              ) : null}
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
