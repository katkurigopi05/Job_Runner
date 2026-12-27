import { InterviewHistoryList } from "@/components/interview-live/history-list";

import { listSessions } from "@/lib/interview-live";
import { initialRead } from "@/lib/interview-page-data";

export default async function InterviewHistoryPage() {
  const initial = await initialRead(listSessions({ limit: 20 }), "Could not load past sessions.");
  return (
    <div className="space-y-6">
      <header className="space-y-1">
        <p className="desk-eyebrow">Live mock interview archive</p>
        <h1>Interview History</h1>
        <p className="desk-subtitle">
          Reopen completed delivery reports, resume paused mock interviews, or remove past
          sessions.
        </p>
      </header>
      <InterviewHistoryList initial={initial} />
    </div>
  );
}
