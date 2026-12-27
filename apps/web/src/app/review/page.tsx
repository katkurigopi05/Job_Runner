import {
  ApiError,
  NEEDS_OWNER,
  api,
  assistantDefault,
  type Application,
  type Profile,
  type ResumeParsed,
  type WorkerControls,
} from "@/lib/api";
import type { ResumeInsights } from "@/lib/resume-insights";
import { PauseSending } from "./pause-sending";
import { ReviewCard } from "./review-card";
import { ErrorPanel } from "@/components/error-panel";
import { RefreshButton } from "@/components/refresh-button";
import { AssistantDock } from "@/components/assistant-dock";

export const dynamic = "force-dynamic";

/**
 * Which résumé this application will actually attach.
 *
 * The tailored one when tailoring has run, otherwise the profile's base. The
 * distinction matters on this screen: approving sends a specific document, and
 * the owner should be looking at that one rather than at whichever résumé
 * happens to be default.
 */
function attachedResumeId(application: Application, profiles: Profile[]): string | null {
  if (application.tailored_resume_id) return application.tailored_resume_id;
  const profile = profiles.find((candidate) => candidate.id === application.profile_id);
  return profile?.base_resume_id ?? null;
}

export default async function ReviewPage() {
  let applications: Application[];
  let profiles: Profile[];
  let defaultProvider: "ollama" | "kaggle";
  let controls: WorkerControls;
  try {
    [applications, profiles, defaultProvider, controls] = await Promise.all([
      api.applications(), api.profiles(), assistantDefault(), api.workerControls(),
    ]);
  } catch (error) {
    if (error instanceof ApiError) return <ErrorPanel error={error} />;
    throw error;
  }

  const waiting = applications
    .filter((application) => NEEDS_OWNER.includes(application.status))
    .sort((a, b) => a.updated_at.localeCompare(b.updated_at));

  // An approved card leaves the queue at once, so the page says where it went.
  const queued = applications.filter(
    (application) => application.status === "running" && application.review?.owner_approved,
  ).length;

  const paused = controls.sending_paused;
  // While paused, nothing that has started or is queued goes any further.
  const heldBack = applications.filter(({ status }) => status === "queued" || status === "running").length;

  // One fetch per distinct résumé, not one per application — several parked
  // applications usually share the same base.
  const wanted = [...new Set(waiting.map((a) => attachedResumeId(a, profiles)).filter(Boolean))];
  const parsed = new Map<string, ResumeParsed>();
  await Promise.all(
    wanted.map(async (id) => {
      try {
        parsed.set(id as string, await api.resumeParsed(id as string));
      } catch {
        // A résumé that will not parse is worth showing as missing rather than
        // failing the whole queue — the rest of the review still stands.
      }
    }),
  );

  const insights = new Map<string, ResumeInsights | ApiError>();
  await Promise.all(
    waiting
      .filter((application) => application.tailored_resume_id)
      .map(async ({ id }) => {
        try {
          insights.set(id, await api.resumeInsights(id));
        } catch (error) {
          // Shown on its own card: one résumé that cannot be checked must not
          // hide the queue, and the API still refuses to approve past a hold.
          if (!(error instanceof ApiError)) throw error;
          insights.set(id, error);
        }
      }),
  );

  return (
    <div className="space-y-10">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-display leading-[1.05] tracking-tight">Review queue</h1>
          <p className="mt-3 max-w-prose text-ink-soft">
            {waiting.length === 0
              ? "Nothing is waiting on you."
              : `${waiting.length} application${waiting.length === 1 ? "" : "s"} filled and held. Oldest first — these are the ones nothing happens to until you decide.`}
          </p>
          <p role="status" className="mt-2 max-w-prose text-sm text-ink-soft">
            {queued > 0
              ? paused
                ? `${queued} approved application${queued === 1 ? "" : "s"} will be sent when sending continues. If something has changed, it comes back here instead.`
                : `${queued} approved application${queued === 1 ? " is" : "s are"} queued to be sent. If something has changed, it comes back here instead.`
              : null}
          </p>
        </div>
        <RefreshButton />
      </header>

      <PauseSending paused={paused} unreadable={controls.settings_unreadable} waiting={heldBack} />

      {waiting.length === 0 ? (
        <p className="border border-dashed border-rule px-6 py-16 text-center text-sm text-ink-faint">
          empty queue
        </p>
      ) : (
        <div className="space-y-8">
          {waiting.map((application, index) => {
            const resumeId = attachedResumeId(application, profiles);
            const checked = insights.get(application.id);
            return (
              <ReviewCard
                key={application.id}
                upNext={index === 0}
                application={application}
                resume={resumeId ? (parsed.get(resumeId) ?? null) : null}
                tailored={Boolean(application.tailored_resume_id)}
                insights={checked instanceof ApiError ? null : (checked ?? null)}
                insightsError={checked instanceof ApiError ? checked.message : null}
              />
            );
          })}
        </div>
      )}

      <AssistantDock defaultProvider={defaultProvider} />
    </div>
  );
}
