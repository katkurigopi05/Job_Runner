"use client";

import {
  CATEGORY_LABELS,
  type CategoryEvaluation,
  type CategoryStatus,
  type CoachAttemptOut,
  type CoachGrade,
} from "@/lib/interview-coach";

const STATUS_STYLE: Record<CategoryStatus, string> = {
  pass: "bg-go-soft text-go",
  warn: "bg-attn-soft text-attn-text",
  flag: "bg-stop-soft text-stop",
  not_measured: "bg-wait-soft text-wait",
};

const STATUS_TEXT: Record<CategoryStatus, string> = {
  pass: "Pass",
  warn: "Warn",
  flag: "Flag",
  not_measured: "Not measured",
};

const GRADE_STYLE: Record<CoachGrade, string> = {
  GOLD: "bg-go-soft text-go border-go/40",
  SILVER: "bg-paper-high text-ink border-rule",
  BRONZE: "bg-attn-soft text-attn-text border-attn/40",
  NOT_PASSED: "bg-stop-soft text-stop border-stop/40",
};

function formatMetricValue(cat: CategoryEvaluation): string | null {
  if (cat.value === null || cat.value === undefined) return null;
  if (cat.unit === "wpm") return `${cat.value} wpm`;
  if (cat.unit === "per_100_words") return `${cat.value} / 100 words`;
  if (cat.unit === "grade_level") return `FK grade ${cat.value}`;
  if (cat.unit === "seconds") return `${cat.value} s`;
  if (cat.unit === "percent") return `${cat.value}%`;
  if (cat.unit === "count") return `${cat.value}`;
  return String(cat.value);
}

function renderAnswerWithConfirmHighlights(text: string) {
  const parts = text.split(/(\[CONFIRM:\s*[^\]]+\])/gi);
  return parts.map((chunk, index) =>
    /^\[CONFIRM:/i.test(chunk) ? (
      <mark key={index} className="rounded bg-attn-soft px-1.5 py-0.5 font-mono text-xs text-attn-text">
        {chunk}
      </mark>
    ) : (
      <span key={index}>{chunk}</span>
    ),
  );
}

function CategoryDetails({ cat }: { cat: CategoryEvaluation }) {
  const d = cat.details ?? {};
  if (cat.id === "power_words" && Array.isArray(d.found) && d.found.length > 0) {
    return (
      <div className="mt-2 flex flex-wrap gap-1.5">
        {(d.found as string[]).map((word, idx) => (
          <span key={idx} className="rounded bg-go-soft px-2 py-0.5 font-mono text-xs text-go">
            {word}
          </span>
        ))}
      </div>
    );
  }
  if (cat.id === "filler_words" && Array.isArray(d.found) && d.found.length > 0) {
    return (
      <div className="mt-2 flex flex-wrap gap-1.5">
        {(d.found as string[]).map((word, idx) => (
          <span key={idx} className="rounded bg-paper-high px-2 py-0.5 font-mono text-xs text-ink-soft">
            {word}
          </span>
        ))}
      </div>
    );
  }
  if (cat.id === "vocabulary" && typeof d.band === "string") {
    return (
      <p className="mt-1 font-mono text-xs text-ink-faint">
        Band: {d.band.replace("_", " & ")}
        {d.sparse_punctuation ? " · sparse punctuation (lower FK confidence)" : ""}
      </p>
    );
  }
  if (cat.id === "pause_counter" && typeof d.longest_sec === "number") {
    return (
      <p className="mt-1 font-mono text-xs text-ink-faint">
        Over 3 s: {String(d.count_gt_3s ?? 0)} · Longest pause: {d.longest_sec.toFixed(2)} s
      </p>
    );
  }
  if (cat.id === "um_counter" && typeof d.count === "number") {
    return <p className="mt-1 font-mono text-xs text-ink-faint">Total ums/uhs counted: {d.count}</p>;
  }
  if (cat.id === "negative_tone" && Array.isArray(d.hits) && d.hits.length > 0) {
    const hits = d.hits as {
      word?: string;
      context?: string;
      class?: string;
      rewrite?: string;
    }[];
    return (
      <div className="mt-2 space-y-1.5 text-xs">
        <p className="font-mono text-ink-faint">Raw matches scanned: {String(d.raw_count ?? hits.length)}</p>
        {hits.map((hit, idx) => (
          <div key={idx} className="rounded border border-rule bg-paper p-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono font-medium">{hit.word}</span>
              <span
                className={`rounded px-1.5 py-0.5 font-mono text-[11px] ${
                  hit.class === "harmful"
                    ? "bg-stop-soft text-stop"
                    : hit.class === "false_positive"
                      ? "bg-wait-soft text-wait"
                      : "bg-go-soft text-go"
                }`}
              >
                {hit.class}
              </span>
            </div>
            {hit.context ? <p className="mt-1 text-ink-soft">“{hit.context}”</p> : null}
            {hit.rewrite ? (
              <p className="mt-1 text-go">
                <b>Neutral rewrite:</b> {hit.rewrite}
              </p>
            ) : null}
          </div>
        ))}
      </div>
    );
  }
  return null;
}

export function InterviewCoachReportView({
  attempt,
  onRetake,
}: {
  attempt: CoachAttemptOut;
  onRetake?: () => void;
}) {
  const { report, guard, mode, model, kaggle_notice } = attempt;

  return (
    <div className="space-y-6">
      {kaggle_notice ? (
        <div role="status" className="rounded-lg border border-attn/40 bg-attn-soft p-3 text-sm text-attn-text">
          <b>Kaggle Qwen4 35B-A3B offline — showing precomputed local metrics.</b> {kaggle_notice}
        </div>
      ) : null}

      <section className="rounded-xl border border-rule bg-paper-raised p-5 space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className={`rounded-md border px-2.5 py-1 font-mono text-xs font-semibold ${GRADE_STYLE[report.grade]}`}>
                {report.grade}
              </span>
              <span
                className={`rounded px-2 py-0.5 font-mono text-xs ${
                  report.overall.result === "PASSED" ? "bg-go-soft text-go" : "bg-stop-soft text-stop"
                }`}
              >
                {report.overall.result}
              </span>
              <span className="rounded bg-paper-high px-2 py-0.5 font-mono text-xs text-ink-soft">
                {mode === "kaggle_qwen4_35b"
                  ? `Made with Kaggle · ${model ?? "Qwen4 35B-A3B"}`
                  : mode === "stub"
                    ? "Stub provider"
                    : "Made locally"}
              </span>
              {mode !== "offline_metrics" ? (
                <span className="rounded bg-go-soft px-2 py-0.5 font-mono text-xs text-go">
                  Fabrication guard: {guard.ok ? "verified" : "fallback to transcript"}
                  {guard.redacted_tokens.length > 0 ? ` (${guard.redacted_tokens.length} marked [CONFIRM])` : ""}
                </span>
              ) : null}
            </div>
            <h3 className="text-lg font-semibold text-ink">{report.headline}</h3>
            <p className="text-sm text-ink-soft">
              Question ({attempt.question_type}): <b>{attempt.question}</b>
              {attempt.target_role ? ` · Target role: ${attempt.target_role}` : ""}
            </p>
          </div>
          {onRetake ? (
            <button
              type="button"
              onClick={onRetake}
              className="rounded-lg bg-brand px-4 py-2 text-sm font-medium text-on-accent"
            >
              Retake this question
            </button>
          ) : null}
        </div>

        {report.progress.length > 0 ? (
          <div className="rounded-lg border border-rule bg-paper p-3 space-y-2">
            <h4 className="text-sm font-semibold">Retake progress vs. previous attempt</h4>
            <div className="flex flex-wrap gap-2">
              {report.progress.map((delta, idx) => (
                <div
                  key={idx}
                  className="inline-flex items-center gap-2 rounded-md border border-rule bg-paper-raised px-2.5 py-1 font-mono text-xs"
                >
                  <span className="text-ink-soft">{delta.id}:</span>
                  <span>
                    {String(delta.before ?? "—")} → <b>{String(delta.after ?? "—")}</b>
                  </span>
                  <span
                    className={`rounded px-1.5 py-0.5 ${
                      delta.direction === "improved"
                        ? "bg-go-soft text-go"
                        : delta.direction === "regressed"
                          ? "bg-stop-soft text-stop"
                          : "bg-wait-soft text-wait"
                    }`}
                  >
                    {delta.direction}
                  </span>
                </div>
              ))}
            </div>
          </div>
        ) : null}

        {report.action_plan.length > 0 ? (
          <div className="rounded-lg border border-rule bg-paper p-4 space-y-2">
            <h4 className="text-sm font-semibold">Top 3 Action Plan (most impactful first)</h4>
            <ol className="list-decimal space-y-1 pl-5 text-sm text-ink">
              {report.action_plan.map((item, idx) => (
                <li key={idx}>{item}</li>
              ))}
            </ol>
          </div>
        ) : null}

        <div className="grid gap-3 md:grid-cols-3">
          {(
            [
              ["Alignment with Role", report.overall.alignment_with_role],
              ["Clarity", report.overall.clarity],
              ["Confidence", report.overall.confidence],
            ] as const
          ).map(([title, dim]) => (
            <div key={title} className="rounded-lg border border-rule bg-paper p-3 space-y-2 text-sm">
              <h4 className="font-semibold">{title}</h4>
              {dim.strengths.length > 0 ? (
                <div>
                  <p className="font-mono text-xs text-go">Strengths</p>
                  <ul className="list-disc space-y-1 pl-4 text-xs text-ink-soft">
                    {dim.strengths.map((s, i) => (
                      <li key={i}>{s}</li>
                    ))}
                  </ul>
                </div>
              ) : null}
              {dim.improvements.length > 0 ? (
                <div>
                  <p className="font-mono text-xs text-attn-text">Improvements</p>
                  <ul className="list-disc space-y-1 pl-4 text-xs text-ink-soft">
                    {dim.improvements.map((s, i) => (
                      <li key={i}>{s}</li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </div>
          ))}
        </div>
      </section>

      <section className="rounded-xl border border-rule bg-paper-raised p-5 space-y-4">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h3 className="text-base font-semibold">Original vs. Coached Spoken Answer</h3>
          <p className="text-xs text-ink-faint">
            Practice from 3–4 bullet points — never memorize word for word.
          </p>
        </div>
        <div className="grid gap-4 md:grid-cols-2">
          <div className="rounded-lg border border-rule bg-paper p-3.5 space-y-2">
            <p className="font-mono text-xs uppercase text-ink-faint">Original transcript (verbatim)</p>
            <p className="whitespace-pre-wrap text-sm leading-relaxed text-ink-soft">
              {report.original_answer}
            </p>
          </div>
          <div className="rounded-lg border border-rule bg-paper p-3.5 space-y-2">
            <p className="font-mono text-xs uppercase text-go">
              Optimized structure (facts bounded by guard)
            </p>
            <p className="whitespace-pre-wrap text-sm leading-relaxed text-ink">
              {renderAnswerWithConfirmHighlights(report.optimized_answer)}
            </p>
          </div>
        </div>
        {report.transcript_issues.length > 0 ? (
          <div className="rounded-lg border border-rule bg-paper p-3 text-xs space-y-1">
            <p className="font-semibold text-ink-soft">
              Speech-to-text transcription notes (not penalized)
            </p>
            <ul className="list-disc pl-4 text-ink-soft">
              {report.transcript_issues.map((issue, idx) => (
                <li key={idx}>
                  Heard <span className="font-mono">“{issue.heard}”</span> → likely{" "}
                  <span className="font-mono font-medium text-ink">“{issue.likely}”</span> (
                  {issue.confidence} confidence)
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </section>

      <section className="space-y-3">
        <h3 className="text-base font-semibold">All 14 Feedback Categories</h3>
        <div className="grid gap-3 md:grid-cols-2">
          {report.categories.map((cat) => {
            const formattedVal = formatMetricValue(cat);
            return (
              <article
                key={cat.id}
                className="rounded-xl border border-rule bg-paper-raised p-4 space-y-2 text-sm"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h4 className="font-semibold text-ink">{CATEGORY_LABELS[cat.id] ?? cat.id}</h4>
                  <div className="flex items-center gap-1.5">
                    {formattedVal ? (
                      <span className="rounded bg-paper-high px-2 py-0.5 font-mono text-xs text-ink">
                        {formattedVal}
                      </span>
                    ) : null}
                    <span className="rounded bg-paper px-1.5 py-0.5 font-mono text-[11px] text-ink-faint">
                      {cat.source}
                    </span>
                    <span
                      className={`rounded px-2 py-0.5 font-mono text-xs font-medium ${STATUS_STYLE[cat.status]}`}
                    >
                      {STATUS_TEXT[cat.status]}
                    </span>
                  </div>
                </div>
                <p className="text-ink">{cat.verdict}</p>
                <CategoryDetails cat={cat} />
                {cat.evidence.length > 0 ? (
                  <div className="text-xs text-ink-soft">
                    <span className="font-mono text-ink-faint">Evidence: </span>
                    {cat.evidence.join(" · ")}
                  </div>
                ) : null}
                {cat.next_steps.length > 0 ? (
                  <ul className="list-disc space-y-0.5 pl-4 text-xs text-ink-soft">
                    {cat.next_steps.map((step, idx) => (
                      <li key={idx}>{step}</li>
                    ))}
                  </ul>
                ) : null}
              </article>
            );
          })}
        </div>
      </section>
    </div>
  );
}
