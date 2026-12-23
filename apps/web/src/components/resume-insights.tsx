"use client";

import { useActionState } from "react";
import { acknowledgeFinding, type ReviewResult } from "@/app/review/actions";
import {
  canAcknowledge,
  isHolding,
  sourceLabel,
  type ResumeFinding,
  type ResumeInsights,
  type ResumeSeniority,
} from "@/lib/resume-insights";

const SEVERITY = {
  blocking: { label: "Blocking", tone: "text-stop" },
  warning: { label: "Warning", tone: "text-attn" },
  info: { label: "Note", tone: "text-ink-soft" },
} as const;

/** D2, D3 and D4 of the résumé check. Shown to the owner, written nowhere. */
export function ResumeInsightsPanel({
  applicationId,
  insights,
}: {
  applicationId: string;
  insights: ResumeInsights;
}) {
  return (
    <div className="space-y-6">
      <section aria-label="Contradictions">
        <h4 className="text-label text-ink-soft">Contradictions</h4>
        {insights.contradictions.length === 0 ? (
          <p className="mt-2 text-sm text-ink-soft">
            None found between this résumé, its source and your profile.
          </p>
        ) : (
          <ul className="mt-2 space-y-3">
            {insights.contradictions.map((finding) => (
              <Finding
                key={finding.id}
                applicationId={applicationId}
                versionId={insights.tailored_version_id}
                finding={finding}
              />
            ))}
          </ul>
        )}
      </section>

      <section aria-label="Transferable skills">
        <h4 className="text-label text-ink-soft">Transferable skills</h4>
        {insights.transferable.length === 0 ? (
          <p className="mt-2 text-sm text-ink-soft">
            No related skill on your résumé for what this posting asks for and it lacks.
          </p>
        ) : (
          <ul className="mt-2 space-y-3">
            {insights.transferable.map((pair) => (
              <li key={`${pair.posting_term}-${pair.backed_skill}`} className="text-sm">
                <p>
                  The posting asks for {pair.posting_term}. Your résumé backs {pair.backed_skill}.
                </p>
                <p className="text-ink-soft">{pair.reason}</p>
                <p className="text-xs text-ink-soft">{sourceLabel(pair.source)}</p>
              </li>
            ))}
          </ul>
        )}
        <p className="mt-2 text-xs text-ink-soft">For you to read. None of this is added to the résumé.</p>
      </section>

      <Seniority seniority={insights.seniority} />
    </div>
  );
}

function Finding({
  applicationId,
  versionId,
  finding,
}: {
  applicationId: string;
  versionId: string;
  finding: ResumeFinding;
}) {
  const [state, run, isPending] = useActionState<ReviewResult | null, FormData>(
    acknowledgeFinding.bind(null, applicationId, versionId, finding.id),
    null,
  );
  const { label, tone } = SEVERITY[finding.severity];
  const mustBeFixed = isHolding(finding) && !canAcknowledge(finding);

  return (
    <li className="border border-rule bg-paper px-3 py-2 text-sm">
      <p>
        <span className={`text-xs ${tone}`}>{label}</span> {finding.message}
      </p>
      <p className="mt-1 text-xs text-ink-soft">
        {finding.origin === "rewrite" ? "From tailoring" : "From your edit"} · {finding.refs.join(", ")}
      </p>
      {mustBeFixed ? (
        <p className="mt-2 text-stop">
          This must be fixed: correct the résumé or your profile so that they agree. It cannot be
          acknowledged.
        </p>
      ) : null}
      {canAcknowledge(finding) ? (
        <form action={run} className="mt-2">
          <button
            type="submit"
            disabled={isPending}
            className="rounded-md border border-rule px-3 py-1.5 text-label hover:border-ink-soft disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ink-soft"
          >
            {isPending ? "Working…" : "Acknowledge"}
          </button>
        </form>
      ) : null}
      {finding.acknowledged_at ? (
        <p className="mt-2 text-xs text-go">Acknowledged for this version</p>
      ) : null}
      {state && !state.ok ? (
        <p role="alert" className="mt-2 text-xs text-stop">{state.message}</p>
      ) : null}
    </li>
  );
}

function years(value: number | null, missing: string): string {
  return value === null
    ? missing
    : `${value.toLocaleString("en-US")} year${value === 1 ? "" : "s"}`;
}

function Seniority({ seniority }: { seniority: ResumeSeniority }) {
  const facts = [
    ["Posting level", seniority.level === "unknown" ? "Not stated" : seniority.level],
    ["Posting asks for", years(seniority.years_required, "Not stated")],
    ["Dated experience", years(seniority.years_dated, "No dated experience")],
    ["Titles", seniority.titles.join(", ")],
    ["Internships, not counted", seniority.internships.join(", ")],
    ["Academic research, not counted", seniority.academic_research.join(", ")],
  ].filter(([, value]) => value);

  return (
    <section aria-label="Seniority">
      <h4 className="text-label text-ink-soft">Seniority</h4>
      <p className="mt-2 text-sm">{seniority.message}</p>
      <dl className="mt-2 grid gap-x-8 gap-y-1 text-sm sm:grid-cols-[minmax(0,14rem)_1fr]">
        {facts.map(([label, value]) => (
          <div key={label} className="contents">
            <dt className="text-xs text-ink-soft">{label}</dt>
            <dd className="break-words">{value}</dd>
          </div>
        ))}
      </dl>
      {seniority.raised_lines.length > 0 ? (
        <div className="mt-3 text-sm">
          <p className="text-attn">Tailoring raised the seniority wording of:</p>
          <ul className="mt-1 space-y-1">
            {seniority.raised_lines.map((line, index) => (
              <li key={index} className="quoted">{line}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}
