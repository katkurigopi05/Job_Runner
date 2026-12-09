import { InterviewCoachWorkspace } from "@/components/interview-coach-workspace";

export default function CoachPage() {
  return (
    <div className="space-y-6">
      <header className="space-y-1">
        <p className="font-mono text-xs uppercase tracking-wider text-ink-faint">
          Practice & feedback · Qwen4 35B-A3B
        </p>
        <h1 className="font-display text-3xl text-ink">Interview Coach</h1>
        <p className="max-w-3xl text-sm text-ink-soft">
          Record or paste one answer to an interview question for a 14-category coached evaluation,
          fabrication-guarded spoken rewrite, and automatic retake progress tracking.
        </p>
      </header>
      <InterviewCoachWorkspace />
    </div>
  );
}
