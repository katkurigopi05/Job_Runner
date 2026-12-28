import type { ResumeDiff } from "@/lib/api";
import {
  comparedLines,
  explanationFor,
  unverifiedIn,
  type ResumeInsights,
} from "@/lib/resume-insights";
import { ChangeExplanationPopover } from "@/components/change-explanation";

/**
 * Which model wrote the document being approved.
 *
 * §7 routes tailoring to the best available provider and, when the daily
 * remote allowance is spent or that provider is unreachable, falls back to the
 * local model rather than refusing. A résumé written by llama3.1 after the
 * allowance ran out is a different document from one written by Gemini, and
 * the moment that difference matters is this screen — where the owner decides
 * whether to send it.
 *
 * Renders "not recorded" rather than nothing when the field is absent. Every
 * résumé tailored before the column existed is in that state, and a silently
 * missing line reads as "no fallback happened", which is the one thing it must
 * not be mistaken for.
 */
function TailoredBy({ model }: { model?: string | null }) {
  return (
    <p className="text-xs text-ink-faint">
      written by{" "}
      {model ? (
        <span className="text-ink-soft">{model}</span>
      ) : (
        <span className="italic">not recorded</span>
      )}
    </p>
  );
}

/** Kept while the fabrication guard was off; the owner checks it before approving. */
function Unverified({ reasons }: { reasons: string[] }) {
  if (reasons.length === 0) return null;
  return (
    <div className="px-3 pb-2 text-xs text-stop">
      <p className="font-medium">Unverified: your résumé does not back this</p>
      <ul className="list-disc pl-4">
        {reasons.map((reason) => (
          <li key={reason}>{reason}</li>
        ))}
      </ul>
    </div>
  );
}

/** The résumé to be sent beside the original, line by line. */
function AgainstOriginal({ insights }: { insights: ResumeInsights | null }) {
  if (insights === null) {
    return (
      <p className="text-sm text-ink-soft">
        The comparison with your original résumé could not be read.
      </p>
    );
  }
  const lines = comparedLines(insights);
  if (lines.length === 0) {
    return <p className="text-sm text-ink-soft">No line differs from your original résumé.</p>;
  }
  return (
    <ul aria-label="Changes from your original résumé" className="space-y-4">
      {lines.map(({ before, line, reasons }, index) => (
        <li key={index} className="border border-rule bg-paper">
          {before && before !== line ? (
            <p className="border-b border-rule px-3 py-2 text-sm text-ink-faint line-through decoration-stop/50">
              {before}
            </p>
          ) : null}
          <p className="px-3 py-2 text-sm">
            {line || <span className="text-ink-faint">Removed</span>}
            {before === line ? <span className="text-xs text-ink-faint"> (moved)</span> : null}
          </p>
          <Unverified reasons={reasons} />
        </li>
      ))}
    </ul>
  );
}

function Score({ label, before, after }: { label: string; before: number; after: number }) {
  const delta = after - before;
  const tone = delta < -0.001 ? "text-stop" : delta > 0.001 ? "text-go" : "text-ink-faint";
  return (
    <div className="flex items-baseline gap-2">
      <span className="w-20 text-xs text-ink-faint">{label}</span>
      <span className="text-sm text-ink-soft">{(Math.round(before * 100)).toLocaleString("en-US")}%</span>
      <span className="text-ink-faint">→</span>
      <span className="text-sm">{(Math.round(after * 100)).toLocaleString("en-US")}%</span>
      {Math.abs(delta) > 0.001 ? (
        <span className={`text-xs ${tone}`}>
          {delta > 0 ? "+" : ""}
          {(Math.round(delta * 100)).toLocaleString("en-US")}
        </span>
      ) : null}
    </div>
  );
}

/**
 * How an ATS reads this résumé, before and after tailoring, against this posting.
 *
 * Both halves are shown and never averaged. They fail independently: a run that
 * raises keyword coverage while lowering the parse score has made the document
 * worse in the way that matters most, because a résumé an ATS cannot segment is
 * a row of empty columns and no amount of keyword matching rescues it.
 *
 * Named skills lead: "all terms" counts every repeated word of the posting,
 * "clients" and "teams" included, and no honest résumé approaches 100% on it.
 *
 * `gained` is the part worth reading. Coverage moving from 31% to 37% says
 * nothing about whether the terms it picked up were worth having; the list of
 * terms does. None of them is invented — tailoring can only surface vocabulary
 * the source résumé already supported, which is what the guard holds.
 */
function AtsPanel({ ats }: { ats: NonNullable<ResumeDiff["ats"]> }) {
  return (
    <div className="space-y-2 border border-rule bg-paper px-3 py-2">
      <p className="text-label tracking-wide text-ink-soft">
        How an ATS reads this
      </p>
      <Score label="parse" before={ats.parse_before} after={ats.parse_after} />
      {ats.skills_before != null && ats.skills_after != null ? (
        <Score label="named skills" before={ats.skills_before} after={ats.skills_after} />
      ) : null}
      <Score label="all terms" before={ats.keywords_before} after={ats.keywords_after} />

      {ats.parse_after < ats.parse_before ? (
        <p className="text-sm text-stop">
          Tailoring made this document harder for a parser to read. That costs more than any
          keyword it gained — check the résumé below before approving.
        </p>
      ) : null}

      {ats.gained.length > 0 ? (
        <p className="text-sm text-ink-soft">
          <span className="text-go">Now matching:</span> {ats.gained.join(", ")}
        </p>
      ) : null}

      {ats.skills_missing && ats.skills_missing.length > 0 ? (
        <p className="text-sm text-ink-soft">
          <span className="text-stop">Named skills not on your résumé:</span>{" "}
          {ats.skills_missing.join(", ")}
        </p>
      ) : null}

      {ats.still_missing.length > 0 ? (
        <p className="text-sm text-ink-faint">
          <span className="text-ink-soft">Still unmatched:</span> {ats.still_missing.join(", ")}.
          These are terms the posting asks for that your résumé does not back. If one
          is genuinely true and simply unwritten, edit your résumé below.
        </p>
      ) : null}
    </div>
  );
}

/**
 * What a person is likely to make of it.
 *
 * Beside the ATS panel and never merged with it. The two answer different
 * questions and can disagree, and the disagreement is the useful part: a
 * rewrite that packs the posting's words into every bullet raises keyword
 * coverage and lowers this. Averaging them would hide exactly the trade the
 * owner is here to judge.
 *
 * Credibility leads the levels because it is the one that ends candidacies and
 * the one tailoring cannot repair — a Skills list naming technologies the
 * experience never shows reads as inflation to a person, whatever it scores on
 * a keyword match.
 */
function RecruiterPanel({ recruiter }: { recruiter: NonNullable<ResumeDiff["recruiter"]> }) {
  const regressed = recruiter.after < recruiter.before;
  return (
    <div className="space-y-2 border border-rule bg-paper px-3 py-2">
      <p className="text-label tracking-wide text-ink-soft">
        How a person reads this
      </p>
      <Score label="overall" before={recruiter.before} after={recruiter.after} />
      <p className="text-xs text-ink-soft">
        shortlist: {recruiter.shortlist_before} → {recruiter.shortlist_after}
      </p>

      {regressed ? (
        <p className="text-sm text-stop">
          Tailoring made this read worse to a human than the original did. If the ATS score went
          up at the same time, the rewrite bought keywords at the cost of the reader — check the
          document below before approving.
        </p>
      ) : null}

      <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs text-ink-soft">
        <div className="flex justify-between">
          <dt>Credibility</dt>
          <dd>{(Math.round(recruiter.credibility_after * 100)).toLocaleString("en-US")}%</dd>
        </div>
        <div className="flex justify-between">
          <dt>10-second scan</dt>
          <dd>{(Math.round(recruiter.scan_after * 100)).toLocaleString("en-US")}%</dd>
        </div>
        <div className="flex justify-between">
          <dt>Qualification</dt>
          <dd>{(Math.round(recruiter.qualification_after * 100)).toLocaleString("en-US")}%</dd>
        </div>
        <div className="flex justify-between">
          <dt>Technical</dt>
          <dd>{(Math.round(recruiter.technical_after * 100)).toLocaleString("en-US")}%</dd>
        </div>
      </dl>

      {recruiter.findings.length > 0 ? (
        <ul className="space-y-1 text-sm text-ink-soft">
          {recruiter.findings.map((finding, index) => (
            <li key={index}>{finding}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

/**
 * What tailoring changed, before it is sent.
 *
 * CLAUDE.md §2.1 says a rewrite may rephrase and re-emphasize but may never
 * introduce a fact the source résumé does not support. The guard enforces
 * that, or marks the line when the owner has switched it off; this screen is
 * where the owner gets to check it. A guard whose
 * decisions are never shown is indistinguishable from a guard that never ran.
 *
 * `rejected` is the number the guard refused and replaced with the original
 * line. It is reported rather than hidden — a high count means the model kept
 * trying to invent, which is worth knowing before approving.
 */
/** The projects in the order this posting's reader meets them. No line was reworded for it. */
function ProjectOrder({ titles, note }: { titles: string[]; note?: string | null }) {
  if (titles.length === 0) {
    return note ? <p className="text-xs text-ink-soft">Projects kept in your own order: {note}.</p> : null;
  }
  return (
    <div className="border border-rule bg-paper px-3 py-2">
      <p className="text-xs text-ink-soft">Your projects reordered for this job. No line was reworded for it.</p>
      <ol className="mt-1 list-decimal pl-5 text-sm">
        {titles.map((title) => (
          <li key={title}>{title}</li>
        ))}
      </ol>
    </div>
  );
}

export function ResumeDiffView(props: { diff: ResumeDiff; insights: ResumeInsights | null }) {
  const records = props.diff.owner_pinned ? [] : (props.diff.grounding ?? []);
  return (
    <>
      {records.length > 0 && (
        <details open={records.some((record) => record.violations.length > 0)}>
          <summary>Source evidence for {records.length} résumé changes</summary>
          {records.map((record, index) => (
            <section key={index} className="my-3 space-y-1 text-sm">
              <code>{record.source_fact_ids.join(", ") || "Missing source"}</code>
              <del className="block text-red-700">{record.original_text}</del>
              <ins className={record.violations.length ? "block text-red-700" : "block text-green-700"}>
                {record.tailored_text}
              </ins>
              {record.violations.map((issue) => (
                <p key={issue.code} role="alert">{issue.code} — {issue.message}</p>
              ))}
            </section>
          ))}
        </details>
      )}
      <ResumeChanges {...props} />
    </>
  );
}

function ResumeChanges({
  diff,
  insights,
}: {
  diff: ResumeDiff;
  insights: ResumeInsights | null;
}) {
  // The reuse paths carry no counts at all: an overnight batch or a cache hit
  // attached a document written in an earlier run, and there is nothing about
  // *this* run to diff. Checked before the counts because `changed` is
  // undefined here, and `undefined === 0` is false — which used to fall
  // through to the branch below and map over an undefined `changes`.
  // Checked before `reused`, which the pinned paths also set. The owner having
  // chosen this document is the more specific fact and the one with
  // consequences: the stored changes describe the résumé theirs was derived
  // from, not the file that will be uploaded, so that file is compared instead.
  if (diff.owner_pinned) {
    const byHand = diff.owner_pinned === "owner_edit";
    return (
      <div className="space-y-3">
        <div className="rounded-[var(--radius)] border border-attn/40 bg-attn-soft px-3 py-2">
          <p className="text-xs text-attn">
            {byHand
              ? "you edited this résumé after tailoring wrote it"
              : "you chose this version from the model comparison"}
          </p>
          <p className="mt-1.5 text-sm text-ink-soft">
            Below is how your version differs from your original résumé. Approving sends your
            version; nothing re-tailors over it.
          </p>
        </div>
        <AgainstOriginal insights={insights} />
        <TailoredBy model={diff.answered_by} />
      </div>
    );
  }

  if (diff.reused) {
    return (
      <div className="space-y-2">
        <p className="text-sm text-ink-soft">
          Reused a résumé tailored for this posting earlier. Nothing was rewritten during this
          run, and no résumé text was sent to a provider.
        </p>
        <AgainstOriginal insights={insights} />
        <TailoredBy model={diff.answered_by} />
        <ProjectOrder titles={diff.project_order ?? []} note={diff.project_order_note} />
      </div>
    );
  }

  const changes = diff.changes ?? [];
  const changed = diff.changed ?? 0;
  const unchanged = diff.unchanged ?? 0;
  const rejected = diff.rejected ?? 0;
  const unverified = changes.filter((change) => unverifiedIn(insights, change).length > 0).length;
  const projectOrder = diff.project_order ?? [];

  if (changed === 0) {
    return (
      <div className="space-y-2">
        <p className="text-sm text-ink-soft">
          {projectOrder.length > 0
            ? "No line was rewritten."
            : "Tailoring changed nothing. Your résumé goes as written."}
          {rejected > 0 ? (
            <>
              {" "}
              <span className="text-attn">
                {(rejected).toLocaleString("en-US")} rewrite{rejected === 1 ? "" : "s"} were refused by the fabrication
                guard.
              </span>
            </>
          ) : null}
        </p>
        <TailoredBy model={diff.answered_by} />
        <ProjectOrder titles={projectOrder} note={diff.project_order_note} />
        {/* Shown even here. "Tailoring changed nothing" and "your résumé
            matches a fifth of what this posting asks for" are different facts,
            and the second is the one that decides whether to apply at all. */}
        {diff.ats ? <AtsPanel ats={diff.ats} /> : null}
        {diff.recruiter ? <RecruiterPanel recruiter={diff.recruiter} /> : null}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="space-y-1">
        <p className="text-xs text-ink-soft">
          {(changed).toLocaleString("en-US")} line{changed === 1 ? "" : "s"} rewritten · {(unchanged).toLocaleString("en-US")} unchanged
          {rejected > 0 ? <span className="text-attn"> · {(rejected).toLocaleString("en-US")} refused by the guard</span> : null}
          {unverified > 0 ? <span className="text-stop"> · {(unverified).toLocaleString("en-US")} unverified</span> : null}
        </p>
        <TailoredBy model={diff.answered_by} />
      </div>

      {diff.ats ? <AtsPanel ats={diff.ats} /> : null}
      {diff.recruiter ? <RecruiterPanel recruiter={diff.recruiter} /> : null}
      <ProjectOrder titles={projectOrder} note={diff.project_order_note} />

      <ul className="space-y-4">
        {changes.map((change, index) => {
          const explanation = explanationFor(insights, change);
          return (
            <li key={index} className="border border-rule bg-paper">
              <p className="border-b border-rule px-3 py-2 text-sm text-ink-faint line-through decoration-stop/50">
                {change.original}
              </p>
              <p className="px-3 py-2 text-sm">{change.tailored}</p>
              <Unverified reasons={unverifiedIn(insights, change)} />
              {change.cleared_reason ? (
                <p className="mt-1 text-xs text-ink-soft">
                  The guard questioned this wording and Qwen4 read it as the same facts: {change.cleared_reason}.
                </p>
              ) : null}
              {explanation ? <ChangeExplanationPopover explanation={explanation} /> : null}
            </li>
          );
        })}
      </ul>

      <p className="text-xs text-ink-faint">
        {unverified > 0 || insights?.guard === "off"
          ? "The fabrication guard was off for this résumé, so a line your résumé does not back is kept and marked unverified. Check each one before approving."
          : "Nothing here may introduce a fact your source résumé does not already support. Anything that tried was rejected and the original kept."}
      </p>
    </div>
  );
}
