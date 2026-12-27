import { fetchApplicationOptions, fetchCompanionReadiness, listCompanions } from "@/lib/companion";
import { initialRead } from "@/lib/interview-page-data";
import { CompanionWorkspace } from "@/components/interview-companion/workspace";

export const metadata = { title: "Interview Companion · Jobrunner" };

export default async function InterviewCompanionPage({ searchParams }: {
  searchParams: Promise<{ session?: string | string[]; application?: string | string[] }>;
}) {
  const query = await searchParams;
  const first = (value?: string | string[]) => (Array.isArray(value) ? value[0] : value)?.trim() ?? "";
  const session = first(query.session);
  const applicationId = first(query.application);
  const [applications, sessions, readiness] = session ? [] : await Promise.all([
    initialRead(fetchApplicationOptions(), "Could not load your applications."),
    initialRead(listCompanions(), "Could not load your sessions."),
    applicationId
      ? initialRead(fetchCompanionReadiness({ applicationId, planId: "", resumeId: "" }), "Could not check readiness.")
      : undefined,
  ]);
  return (
    <div className="space-y-6">
      <header className="space-y-1">
        <h1>Interview Companion</h1>
        <p className="desk-subtitle">
          For a real interview that allows notes. Type a question, or let it hear the call&apos;s tab, and
          get an outline quoted from your own records, on this Mac. To practise, use the mock interview instead.
        </p>
      </header>
      <CompanionWorkspace applications={applications} sessions={sessions} initialReadiness={readiness} />
    </div>
  );
}
