import { CodingWorkspace } from "@/components/interview-coding/coding-workspace";

export default function InterviewCodingPage() {
  return (
    <div className="space-y-6">
      <header className="space-y-1">
        <p className="desk-eyebrow">Coding practice</p>
        <h1>Coding</h1>
        <p className="desk-subtitle">
          Solve a problem in Python or JavaScript, run it against the examples, then submit it to
          the hidden tests.
        </p>
      </header>
      <CodingWorkspace />
    </div>
  );
}
