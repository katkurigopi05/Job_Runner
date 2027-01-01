"use client";

import { useActionState, useState } from "react";
import { useFormStatus } from "react-dom";
import { BorderBeam } from "border-beam";
import type { Application, Readiness, ResumeParsed, Screening } from "@/lib/api";
import { approvalHold, type ResumeInsights } from "@/lib/resume-insights";
import { usePrefersReducedMotion, useResolvedTheme } from "@/lib/display";
import { ResumePreview } from "@/components/resume-preview";
import { ResumeEditor } from "@/components/resume-editor";
import { ResumeDiffView } from "@/components/resume-diff";
import { ResumeInsightsPanel } from "@/components/resume-insights";
import { TailoringCompare } from "@/components/tailoring-compare";
import { CoverLetterView } from "@/components/cover-letter";
import { FillRate, StatusPill } from "@/components/status";
import { POSTING_LINK } from "@/lib/external";
import {
  approve,
  reject,
  saveApplicationResume,
  submitOtp,
  type ReviewResult,
} from "./actions";
import { SettleSend } from "./settle-send";

function Submitting({
  children,
  tone,
  form,
  pending: forced,
  heldBy,
}: {
  children: React.ReactNode;
  tone: "go" | "stop";
  /**
   * Associates the button with a form it does not sit inside.
   *
   * The approve form no longer wraps the document panels — several of those
   * render forms of their own, and a nested `<form>` is dropped by the HTML
   * parser on the server render, which silently disables the inner one until
   * the page is navigated to client-side.
   */
  form?: string;
  /** `useFormStatus` reads the enclosing form, so a detached button passes its own. */
  pending?: boolean;
  /** Id of the text saying why the button is disabled. */
  heldBy?: string;
}) {
  const status = useFormStatus();
  const busy = forced ?? status.pending;
  const base =
    "rounded-md px-5 py-2.5 text-label transition-colors disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2";
  const tones = {
    go: "bg-attn text-on-accent hover:bg-attn/90 focus-visible:outline-ink-soft",
    stop: "border border-stop/50 text-stop hover:bg-stop-soft focus-visible:outline-stop",
  };
  return (
    <button
      type="submit"
      form={form}
      disabled={busy || heldBy !== undefined}
      aria-describedby={heldBy}
      className={`${base} ${tones[tone]}`}
    >
      {busy ? "Working…" : children}
    </button>
  );
}

/** Three times the library's cycle: it circles a heading that is being read. */
const BEAM_SECONDS = 6;

export function ReviewCard({
  application,
  resume,
  tailored,
  insights,
  insightsError,
  upNext = false,
}: {
  application: Application;
  resume: ResumeParsed | null;
  tailored: boolean;
  /** Null when nothing was tailored, or when the checks could not be read. */
  insights: ResumeInsights | null;
  insightsError: string | null;
  /** The oldest card in the queue: the next thing to decide, and the only one lit. */
  upNext?: boolean;
}) {
  const theme = useResolvedTheme();
  const reducedMotion = usePrefersReducedMotion();
  const review = application.review ?? {};
  // Defect #16: the ledger stopped this one, and approving may not help.
  const ledgerStop = Boolean(
    review.submission_uncertain ||
      review.submission_conflict_application_id ||
      review.submission_recorded_application_id,
  );
  const parkTitle = review.submission_uncertain
    ? "Submission uncertain"
    : review.submission_conflict_application_id
      ? "Submission conflict"
      : review.submission_recorded_application_id
        ? "Already submitted"
        : "Parked for review";
  const unanswered = review.unanswered ?? [];
  const required = unanswered.filter((q) => q.required !== false);

  const asked = Object.fromEntries(required.map((q, index) => [q.key ?? `q${index}`, JSON.stringify(q)]));
  const approveAction = approve.bind(null, application.id, application.review_fingerprint, asked);
  const rejectAction = reject.bind(null, application.id);
  const otpAction = submitOtp.bind(null, application.id);

  const [approveState, runApprove, approving] = useActionState<ReviewResult | null, FormData>(
    approveAction,
    null,
  );
  // The approve button lives outside the form it submits — see `Submitting`.
  const approveFormId = `approve-${application.id}`;
  const hold = approvalHold(insights);
  const holdId = `hold-${application.id}`;
  const [rejectState, runReject] = useActionState<ReviewResult | null, FormData>(rejectAction, null);
  const [otpState, runOtp] = useActionState<ReviewResult | null, FormData>(otpAction, null);
  // A refusal over an unsettled send stops being true once the owner settles it.
  const [settled, setSettled] = useState<(ReviewResult | null)[]>([]);
  const results = [approveState, rejectState].filter(
    (result): result is ReviewResult => result !== null && !settled.includes(result),
  );

  const host = (() => {
    try {
      return new URL(application.url).host;
    } catch {
      return application.url;
    }
  })();

  return (
    <article className="rounded-xl border border-rule bg-paper-raised">
      {/* A light travelling round the heading of the card that is next.
          Clay means "this needs you" (globals.css, rule 2), hence the warm
          palette with its hue held still; a light on every card would say
          nothing about any of them.

          Every card is wrapped and `active` does the choosing, so the tree
          keeps its shape: wrapping only the lit one would remount the next
          card when it moves up, and drop the answers typed into it.

          Round the heading and not the card, which runs to several screens:
          the library sweeps by angle, so on a tall box the light spends its
          cycle on the long sides, out of view. `theme` is passed because the
          library's `auto` never reads `[data-theme]`; `borderRadius` because
          it takes a detected radius of zero for "not found" and rounds the
          corners to 16px; and it leaves reduced motion to its caller. */}
      <BorderBeam
        active={upNext && !reducedMotion}
        theme={theme}
        size="md"
        colorVariant="sunset"
        staticColors
        borderRadius={12}
        duration={BEAM_SECONDS}
      >
        <header className="flex flex-wrap items-start justify-between gap-4 rounded-t-xl border-b border-rule px-5 py-5">
          <div className="min-w-0">
            <h2 className="text-2xl leading-tight">{host}</h2>
            <a
              href={application.url}
              {...POSTING_LINK}
              className="mt-1 block truncate text-xs text-ink-faint underline-offset-4 hover:text-ink-soft hover:underline"
            >
              {application.url}
            </a>
          </div>
          <div className="flex flex-col items-end gap-2">
            <StatusPill status={application.status} reason={application.failure_reason} />
            <FillRate rate={review.fill_rate} />
          </div>
        </header>
      </BorderBeam>

      <ReadinessPanel readiness={review.readiness} />

      <ScreeningPanel screening={review.screening} />

      {review.cover_letter ? (
        <section className="border-b border-rule px-5 py-5">
          <p className="text-xs text-ink-faint">
            cover letter — every sentence traced back to your résumé before it got here
            {review.cover_letter.answered_by ? ` · written by ${review.cover_letter.answered_by}` : null}
          </p>
          {review.cover_letter.text ? (
            <p className="mt-2 whitespace-pre-wrap leading-relaxed">
              {review.cover_letter.text}
            </p>
          ) : (
            /* A refusal has to read differently from a form that never asked.
               The guard offers no fallback here, so the alternative to a bad
               letter is none — and whether to write one by hand is yours. */
            <p className="mt-2 text-xs text-stop">
              the guard refused this letter
              {review.cover_letter.rejected_reason
                ? `: ${review.cover_letter.rejected_reason}`
                : "."}
            </p>
          )}
        </section>
      ) : null}

      {application.status === "needs_otp" ? (
        <form action={runOtp} className="border-b border-rule px-5 py-5">
          <label htmlFor={`otp-${application.id}`} className="text-xs text-ink-soft">
            The site sent a one-time code
          </label>
          <div className="mt-2 flex gap-3">
            <input
              id={`otp-${application.id}`}
              name="code"
              inputMode="numeric"
              autoComplete="one-time-code"
              className="w-40 rounded-lg border border-rule bg-paper px-3 py-2 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ink-soft"
            />
            <Submitting tone="go">Send code</Submitting>
          </div>
          {otpState ? (
            <p className={`mt-3 text-xs ${otpState.ok ? "text-go" : "text-stop"}`}>
              {otpState.message}
            </p>
          ) : null}
        </form>
      ) : null}

      <form id={approveFormId} action={runApprove}>
        {review.reason ? (
          <section className={`border-b border-rule px-5 py-5 ${ledgerStop ? "bg-stop/5" : ""}`}>
            <h3
              className={`text-label ${
                ledgerStop ? "text-stop" : "text-attn"
              }`}
            >
              {parkTitle}
            </h3>
            <p
              className={`mt-2 max-w-prose text-sm ${ledgerStop ? "text-stop" : "text-ink-soft"}`}
            >
              {review.reason}
            </p>
            {review.submission_conflict_application_id ? (
              <p className="mt-2 text-xs text-ink-soft">
                This job has already been recorded by application{" "}
                <span >{review.submission_conflict_application_id}</span>.
                Approving cannot submit. You can reject this application, mark it submitted if
                already sent
                {review.submission_conflict_by_canonical
                  ? ", or split the posting out of the group"
                  : ""}
                .
              </p>
            ) : null}
            {review.submission_recorded_application_id ? (
              <p className="mt-2 text-xs text-ink-soft">
                This job was already sent, through application{" "}
                <span >{review.submission_recorded_application_id}</span>.
                Approving cannot send it again. Reject this application.
              </p>
            ) : null}
          </section>
        ) : null}

        {required.length > 0 ? (
          <section className="border-b border-rule px-6 py-6">
            <h3 className="text-label text-attn">
              {(required.length).toLocaleString("en-US")} Question{required.length === 1 ? "" : "s"} The agent would not guess
            </h3>
            <p className="mt-2 max-w-prose text-sm text-ink-soft">
              Quoted exactly as the employer wrote them. Answer in your own words — nothing here is
              generated for you.
            </p>
            <ul className="mt-5 space-y-6">
              {required.map((question, index) => {
                const key = question.key ?? `q${index}`;
                const id = `${application.id}-${key}`;
                const typed = approveState?.typed?.answers[asked[key]] ?? "";
                return (
                  <li key={asked[key]}>
                    <label htmlFor={id} className="quoted block">
                      {question.question}
                    </label>
                    {question.options?.length ? (
                      <select
                        // React does not apply a new default to a select already on the page.
                        key={typed}
                        id={id}
                        name={`answer:${key}`}
                        defaultValue={typed}
                        className="mt-3 w-full max-w-lg rounded-lg border border-rule bg-paper px-3 py-2 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ink-soft"
                      >
                        <option value="">— choose —</option>
                        {question.options.map((option) => (
                          <option key={option.value} value={option.value}>
                            {option.label}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <textarea
                        id={id}
                        name={`answer:${key}`}
                        defaultValue={typed}
                        rows={question.kind === "textarea" || question.kind === "cover_letter" ? 5 : 2}
                        className="mt-3 w-full rounded-lg border border-rule bg-paper px-3 py-2 leading-relaxed focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ink-soft"
                      />
                    )}
                  </li>
                );
              })}
            </ul>
          </section>
        ) : !review.reason ? (
          <section className="border-b border-rule px-5 py-5">
            <p className="text-sm text-ink-soft">
              Every required field was filled from your profile. Nothing is waiting on an answer —
              only on your approval.
            </p>
          </section>
        ) : null}
      </form>

      {review.base_resume ? (
          <div className="border-b border-rule px-6 py-3">
            <p className="text-label text-ink-soft">
              Started from
            </p>
            <p className="mt-1 text-sm">
              Résumé v{(review.base_resume.version).toLocaleString("en-US")}
              <span className="text-ink-soft"> — {review.base_resume.reason}</span>
            </p>
            {review.base_resume.required && review.base_resume.required.length > 0 ? (
              <p className="mt-1 text-xs text-ink-soft">
                Backs {review.base_resume.required.length - (review.base_resume.missing?.length ?? 0)} of{" "}
                {review.base_resume.required.length} required skills
                {review.base_resume.missing && review.base_resume.missing.length > 0
                  ? ` — not on it: ${review.base_resume.missing.join(", ")}`
                  : ""}
              </p>
            ) : null}
            {review.base_resume.considered && review.base_resume.considered.length > 1 ? (
              <p className="mt-1 text-xs text-ink-soft">
                {review.base_resume.considered
                  .map(
                    (c) =>
                      `v${c.version}${c.covered != null ? ` ${c.covered}/${review.base_resume?.required?.length ?? 0}` : ""} ${c.score.toFixed(3)}`,
                  )
                  .join("  ·  ")}
              </p>
            ) : null}
          </div>
        ) : null}

      {review.github_code_evidence ? (
        <details className="border-b border-rule px-6 py-4">
          <summary className="cursor-pointer text-label text-ink-soft">
            Live GitHub evidence
          </summary>
          <div className="mt-2 space-y-1 text-sm text-ink-soft">
            <p>{review.github_code_evidence.repositories_checked} repositories checked.</p>
            {review.github_code_evidence.implemented_skills.length > 0 ? (
              <p>Implementation found, contribution unconfirmed{" "}
                ({review.github_code_evidence.implemented_skills.join(", ")}).</p>
            ) : null}
            {review.github_code_evidence.limitations.map((item) => <p key={item}>{item}</p>)}
          </div>
        </details>
      ) : null}
      {review.resume_diff ? (
          <details className="border-b border-rule px-6 py-4" open>
            <summary className="cursor-pointer text-label text-ink-soft hover:text-ink">
              What tailoring changed
            </summary>
            <div className="mt-4">
              <ResumeDiffView diff={review.resume_diff} insights={insights} />
            </div>
          </details>
        ) : null}

        {insights || insightsError ? (
          <details className="border-b border-rule px-6 py-4" open>
            <summary className="cursor-pointer text-label text-ink-soft hover:text-ink">
              Résumé checks
            </summary>
            <div className="mt-4">
              {insights ? (
                <ResumeInsightsPanel applicationId={application.id} insights={insights} />
              ) : (
                <p className="text-sm text-stop">
                  The résumé could not be checked: {insightsError}
                </p>
              )}
            </div>
          </details>
        ) : null}

        {/* Open by default, unlike the comparison below. This is a document
            about to be sent under the owner's name and it was written by a
            model — reading it is part of approving, not an optional detail.
            Absent entirely when the form never asked, which most do not. */}
        {review.cover_letter ? (
          <details className="border-b border-rule px-6 py-4" open>
            <summary className="cursor-pointer text-label text-ink-soft hover:text-ink">
              Cover letter
            </summary>
            <div className="mt-4">
              <CoverLetterView letter={review.cover_letter} applicationId={application.id} />
            </div>
          </details>
        ) : null}

        {/* Below the diff, not instead of it: the diff says what tailoring did
            to the document being sent, and this asks whether a different model
            would have done better. Collapsed by default because running it
            uploads the résumé again. */}
        <details className="border-b border-rule px-6 py-4">
          <summary className="cursor-pointer text-label text-ink-soft hover:text-ink">
            Compare models
          </summary>
          <div className="mt-4">
            <TailoringCompare
              applicationId={application.id}
              candidates={review.tailoring_comparison}
              selectedResumeId={application.tailored_resume_id}
            />
          </div>
        </details>

        <AttachedResume
          applicationId={application.id}
          resume={resume}
          tailored={tailored}
          editable={application.status === "needs_review"}
        />

        <FilledSummary review={review} />

        {/* Above the buttons: below them it lands off the screen of whoever tabbed there. */}
        {results.map((result) => (
          <p
            key={result.message}
            role="status"
            className={`px-5 pt-5 text-sm ${result.ok ? "text-go" : "text-stop"}`}
          >
            {result.message}
          </p>
        ))}

        {review.submission_uncertain ? (
          <SettleSend
            applicationId={application.id}
            onSettled={() => setSettled([approveState, rejectState])}
          />
        ) : (
          <footer className="flex flex-wrap items-center gap-4 px-5 py-5">
            {hold ? <p id={holdId} className="w-full text-sm text-stop">{hold}</p> : null}
            {/* Both belong to the approve form above by id, not by nesting. */}
            <Submitting
              tone="go"
              form={approveFormId}
              pending={approving}
              heldBy={hold ? holdId : undefined}
            >
              Approve &amp; submit
            </Submitting>
            <input
              form={approveFormId}
              name="note"
              defaultValue={approveState?.typed?.note ?? ""}
              placeholder="note to self (optional)"
              className="min-w-0 flex-1 rounded-lg border border-rule bg-paper px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ink-soft"
            />
          </footer>
        )}

      {/* Not while a send may have arrived: rejecting says it was never sent. */}
      {review.submission_uncertain ? null : (
        <form action={runReject} className="border-t border-rule px-6 py-4">
          <div className="flex items-center gap-4">
            <Submitting tone="stop">Reject</Submitting>
            <p className="text-xs text-ink-faint">
              Marks it failed as rejected_at_review. Nothing is sent.
            </p>
          </div>
        </form>
      )}
    </article>
  );
}

function FilledSummary({ review }: { review: NonNullable<Application["review"]> }) {
  const filled = review.filled ?? [];
  if (filled.length === 0) return null;

  return (
    <details className="border-b border-rule px-6 py-4">
      <summary className="cursor-pointer text-label text-ink-soft hover:text-ink">
        {(filled.length).toLocaleString("en-US")} Field{filled.length === 1 ? "" : "s"} Filled from your profile
      </summary>
      <dl className="mt-4 grid gap-x-8 gap-y-3 sm:grid-cols-[minmax(0,14rem)_1fr]">
        {filled.map((field, index) => (
          <div key={`${field.key ?? index}`} className="contents">
            <dt className="text-xs text-ink-faint">{field.label ?? field.key}</dt>
            <dd className="text-sm break-words">{String(field.value ?? "")}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}


/**
 * The document that will be uploaded — and, while the application is parked,
 * the place to change it.
 *
 * It was read-only until now, which left a badly-worded tailored bullet with
 * two outcomes: reject the application, or send it anyway. Editing the base on
 * the résumés page did not help, because a résumé already tailored for this
 * posting is not the base.
 *
 * The edit is scoped to this application. On this screen the subject is one
 * employer, and quietly turning one posting's phrasing into the starting point
 * for every future application is not what fixing a line means — so the
 * profile's base moves only if the owner says to, below the editor.
 */
function AttachedResume({
  applicationId,
  resume,
  tailored,
  editable,
}: {
  applicationId: string;
  resume: ResumeParsed | null;
  tailored: boolean;
  /** Only while parked. A running application is mid-fill; a submitted one has sent its file. */
  editable: boolean;
}) {
  const saveEdit = saveApplicationResume.bind(null, applicationId);

  if (resume === null) {
    return (
      <section className="border-b border-rule px-5 py-5">
        <h3 className="text-label text-stop">
          No résumé attached
        </h3>
        <p className="mt-2 max-w-prose text-sm text-ink-soft">
          Every ATS form has a required résumé field. Set a base résumé on the profile before
          approving this, or the submission will fail on the far side.
        </p>
      </section>
    );
  }

  return (
    <details className="border-b border-rule px-6 py-4" open>
      <summary className="cursor-pointer text-label text-ink-soft hover:text-ink">
        Résumé to be sent
        <span className="ml-2 text-ink-faint">
          {tailored ? "· tailored for this posting" : "· profile base, unmodified"}
          {resume.layout
            ? ` · ${resume.layout.pages} ${resume.layout.pages === 1 ? "page" : "pages"}`
            : ""}
          {editable ? " · editable" : ""}
        </span>
      </summary>
      {/* Where the PDF's text falls on its pages. Shown above the editor,
          which is where a line too many can be taken out. */}
      {resume.layout && resume.layout.findings.length > 0 ? (
        <ul className="mt-3 max-w-prose space-y-1 border-l-2 border-attn pl-3 text-sm text-ink-soft">
          {resume.layout.findings.map((finding) => (
            <li key={`${finding.code}-${finding.page}-${finding.detail}`}>{finding.detail}</li>
          ))}
        </ul>
      ) : null}
      <div className="mt-4">
        {editable ? (
          <ResumeEditor
            parsed={resume}
            action={saveEdit}
            editLabel="Edit before sending"
            extra={<AdoptBase />}
            note={
              <>
                Blank lines are dropped and an emptied section is removed, so what gets saved is
                what you see with the empties gone. Saving renders a new PDF and attaches it to
                this application only — your base résumé and every other application are left
                alone unless you tick the box above.
              </>
            }
          />
        ) : (
          <ResumePreview parsed={resume} />
        )}
      </div>
    </details>
  );
}

/** The opt-in that widens an edit from this application to the profile. */
function AdoptBase() {
  return (
    <label className="flex items-start gap-2.5 text-sm text-ink-soft">
      <input
        type="checkbox"
        name="adopt"
        className="mt-0.5 size-4 shrink-0 accent-go focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ink-soft"
      />
      <span>
        Also make this my base résumé
        <span className="mt-0.5 block text-xs text-ink-faint">
          Off by default. A résumé tailored for this posting makes a poor starting point for the
          next one — tick this only for a fix that is true everywhere, like a typo or a changed
          phone number.
        </span>
      </span>
    </label>
  );
}


/**
 * Questions read off the form before anything was answered.
 *
 * A knock-out is one this profile visibly fails — worth seeing before you
 * spend the effort. A caution is a question restricted in some jurisdictions;
 * it changes nothing on its own, and you may well decide it is just badly
 * worded.
 */
function ReadinessPanel({ readiness }: { readiness?: Readiness | null }) {
  // Absent on every application parked before this shipped, and on any run
  // that never reached the fill. Rendering a zero there would invent a verdict.
  if (!readiness) return null;

  const { score, tier, ready, components, blockers } = readiness;
  const measured = components.filter((c) => c.measured);
  const unmeasured = components.filter((c) => !c.measured);

  return (
    <section className="border-b border-rule px-5 py-5">
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <h3 className="text-label text-ink-soft">Readiness</h3>
        {score === null ? (
          // Not a low score. An application nobody could measure and one that
          // measured badly are different answers and must not look alike at
          // the moment of sending.
          <p className="text-xs text-ink-faint">not assessed — too little measured</p>
        ) : (
          <p className="text-2xl leading-none">
            {(Math.round(score * 100)).toLocaleString("en-US")}
            <span className="ml-2 text-label text-ink-soft">
              {tier}
            </span>
          </p>
        )}
      </div>

      {blockers.length > 0 ? (
        <div className="mt-3 rounded-[var(--radius)] border border-stop/40 bg-stop-soft px-3 py-2">
          <p className="text-xs text-stop">
            {blockers.length === 1
              ? "one thing is stopping this going"
              : `${blockers.length} things are stopping this going`}
          </p>
          <ul className="mt-2 space-y-1">
            {blockers.map((blocker) => (
              <li key={`${blocker.code}:${blocker.detail}`} className="text-xs text-stop/80">
                {blocker.detail}
              </li>
            ))}
          </ul>
        </div>
      ) : ready ? null : (
        <p className="mt-3 text-xs text-attn">
          nothing blocks this — it simply scores below the floor. Approving is still yours.
        </p>
      )}

      {measured.length > 0 ? (
        <dl className="mt-4 grid grid-cols-2 gap-x-6 gap-y-2 sm:grid-cols-4">
          {measured.map((component) => (
            <div key={component.name}>
              <dt className="text-label text-ink-soft">
                {component.name}
              </dt>
              <dd className="text-lg leading-tight">
                {(Math.round(component.score * 100)).toLocaleString("en-US")}
              </dd>
              <dd className="text-xs text-ink-faint">{component.finding}</dd>
            </div>
          ))}
        </dl>
      ) : null}

      {unmeasured.length > 0 ? (
        // Named rather than dropped: a component that disappears when its
        // input does reads as one that passed.
        <ul className="mt-3 space-y-1">
          {unmeasured.map((component) => (
            <li key={component.name} className="text-xs text-ink-faint">
              {component.name}: {component.finding}
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}

function ScreeningPanel({ screening }: { screening?: Screening | null }) {
  if (!screening) return null;
  const { knock_outs: knockOuts, cautions } = screening;
  if (knockOuts.length === 0 && cautions.length === 0) return null;

  return (
    <section className="border-b border-rule px-5 py-5">
      {knockOuts.length > 0 ? (
        <div className="rounded-[var(--radius)] border border-stop/40 bg-stop-soft px-3 py-2">
          <p className="text-xs text-stop">
            {knockOuts.length === 1
              ? "this form asks a question your profile likely fails"
              : `this form asks ${knockOuts.length} questions your profile likely fails`}
          </p>
          <ul className="mt-2 space-y-1">
            {knockOuts.map((question) => (
              <li key={question.key} className="text-xs text-stop/80">
                “{question.label}” — {question.reason}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {cautions.length > 0 ? (
        <div
          className={`rounded-[var(--radius)] border border-attn/40 bg-attn-soft px-3 py-2 ${
            knockOuts.length > 0 ? "mt-3" : ""
          }`}
        >
          <p className="text-xs text-attn">worth knowing before you answer</p>
          <ul className="mt-2 space-y-1">
            {cautions.map((question) => (
              <li key={question.key} className="text-xs text-attn/80">
                “{question.label}” — {question.reason}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}
