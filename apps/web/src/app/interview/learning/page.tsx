import { LearningPlanView } from "@/components/interview-live/learning-view";

export default function InterviewLearningPage() {
  return (
    <div className="space-y-6">
      <header className="space-y-1">
        <p className="desk-eyebrow">Live mock interview plan</p>
        <h1>Learning Plan</h1>
        <p className="desk-subtitle">
          Focused drills built from your recent completed sessions, paired with questions from the
          bank you can practise right away.
        </p>
      </header>
      <LearningPlanView />
    </div>
  );
}
