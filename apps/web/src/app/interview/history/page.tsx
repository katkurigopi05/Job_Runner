import { InterviewHistoryList } from "@/components/interview-live/history-list";

export default function InterviewHistoryPage() {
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
      <InterviewHistoryList />
    </div>
  );
}
