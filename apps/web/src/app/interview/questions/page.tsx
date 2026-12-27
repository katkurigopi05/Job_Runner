import { QuestionBankView } from "@/components/interview-live/question-bank-view";

import { fetchBankQuestions } from "@/lib/interview-live-insights";
import { initialRead } from "@/lib/interview-page-data";

export default async function InterviewQuestionsPage() {
  const initial = await initialRead(fetchBankQuestions({ limit: 20 }), "Could not load question bank.");
  return (
    <div className="space-y-6">
      <header className="space-y-1">
        <p className="desk-eyebrow">Live mock interview bank</p>
        <h1>Question Bank</h1>
        <p className="desk-subtitle">
          Browse saved bank questions, see how often you have answered them, and pick up to 10 for
          a focused practice session.
        </p>
      </header>
      <QuestionBankView initial={initial} />
    </div>
  );
}
