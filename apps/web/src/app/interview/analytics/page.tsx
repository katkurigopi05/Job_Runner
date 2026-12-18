import { InterviewAnalyticsView } from "@/components/interview-live/analytics-view";

export default function InterviewAnalyticsPage() {
  return (
    <div className="space-y-6">
      <header className="space-y-1">
        <p className="desk-eyebrow">Live mock interview insights</p>
        <h1>Interview Analytics</h1>
        <p className="desk-subtitle">
          Track pace, filler rate, STAR completeness, and answered share across completed mock
          interviews.
        </p>
      </header>
      <InterviewAnalyticsView />
    </div>
  );
}
