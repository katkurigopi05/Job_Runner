import { AnyJobPractice } from "@/components/interview-anyjob/practice";

export const metadata = { title: "Practise for any job · Jobrunner" };

export default function AnyJobInterviewPage() {
  return (
    <div className="space-y-6">
      <header className="space-y-1">
        <h1>Practise for any job</h1>
        <p className="desk-subtitle">
          Choose a job and talk. The interviewer asks about that job and follows up on what you said.
          Practice only: do not use it during a real interview.
        </p>
      </header>
      <AnyJobPractice />
    </div>
  );
}
