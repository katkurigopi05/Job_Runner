import { Suspense } from "react";
import { CompanionWorkspace } from "@/components/interview-companion/workspace";

export const metadata = { title: "Interview Companion · Jobrunner" };

export default function InterviewCompanionPage() {
  return (
    <div className="space-y-6">
      <header className="space-y-1">
        <h1>Interview Companion</h1>
        <p className="desk-subtitle">
          For a real interview that allows notes. Type a question, or let it hear the call&apos;s tab, and
          get an outline quoted from your own records, on this Mac. To practise, use the mock interview instead.
        </p>
      </header>
      <Suspense fallback={<p role="status" className="text-sm text-ink-soft">Loading…</p>}>
        <CompanionWorkspace />
      </Suspense>
    </div>
  );
}
