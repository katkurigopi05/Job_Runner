"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DIFFICULTY_LABELS, INTERVIEW_TYPE_LABELS } from "@/lib/interview-live";
import {
  WEAKNESS_LABELS,
  createPracticeSession,
  fetchLearningPlan,
  formatWeaknessValue,
  type LearningPlan,
} from "@/lib/interview-live-insights";

export function LearningPlanView() {
  const router = useRouter();
  const [plan, setPlan] = useState<LearningPlan | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [startingKey, setStartingKey] = useState<string | null>(null);
  const [startError, setStartError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await fetchLearningPlan();
      setPlan(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load learning plan.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function handlePractiseOne(questionKey: string) {
    if (startingKey) return;
    setStartingKey(questionKey);
    setStartError(null);
    try {
      const session = await createPracticeSession({
        question_keys: [questionKey],
        difficulty: "adaptive",
        duration_minutes: 15,
      });
      router.push(`/interview/live?session=${encodeURIComponent(session.id)}`);
    } catch (err) {
      setStartError(err instanceof Error ? err.message : "Could not start practice session.");
      setStartingKey(null);
    }
  }

  if (loading) {
    return (
      <section className="desk-card">
        <p role="status" className="text-sm text-ink-soft">
          Loading learning plan…
        </p>
      </section>
    );
  }

  if (error) {
    return (
      <section className="desk-card space-y-3">
        <p role="alert" className="aside aside-stop py-1 text-sm text-stop">
          {error}
        </p>
        <Button variant="secondary" size="sm" onClick={() => void load()}>
          Retry
        </Button>
      </section>
    );
  }

  if (!plan || plan.focus.length === 0) {
    return (
      <section className="desk-card space-y-3 py-6" data-testid="learning-empty">
        <h2 className="text-base font-medium text-ink">Not enough history yet</h2>
        <p className="max-w-xl text-sm text-ink-soft" data-testid="learning-note">
          {plan?.note ??
            "Complete a few mock interviews so we can pick targeted practice questions for your next session."}
        </p>
        <Link
          href="/interview/live"
          className="primary-action inline-flex items-center text-xs"
        >
          Start a mock interview
        </Link>
      </section>
    );
  }

  return (
    <div className="space-y-6">
      {plan.note ? (
        <p className="rounded-lg border border-rule bg-paper-high px-4 py-2.5 text-xs text-ink-soft" data-testid="learning-note">
          {plan.note}
        </p>
      ) : null}

      {startError ? (
        <p role="alert" className="aside aside-stop py-1 text-sm text-stop">
          {startError}
        </p>
      ) : null}

      <div className="space-y-5" data-testid="learning-focus-list">
        {plan.focus.map((area) => (
          <section key={area.weakness.category} className="desk-card space-y-4">
            <header className="flex flex-wrap items-start justify-between gap-3 border-b border-rule pb-3">
              <div className="space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-base font-medium text-ink">
                    {WEAKNESS_LABELS[area.weakness.category]}
                  </h2>
                  <Badge variant="attn">{formatWeaknessValue(area.weakness)}</Badge>
                </div>
                <p className="text-xs text-ink-faint tabular-nums">
                  Target: {area.weakness.target} · Based on {area.weakness.over_answers}{" "}
                  {area.weakness.over_answers === 1 ? "answer" : "answers"}
                </p>
              </div>
            </header>

            <p className="max-w-3xl text-sm leading-relaxed text-ink-soft">{area.guidance}</p>

            {area.practice.length === 0 ? (
              <p className="text-xs text-ink-faint">
                No matching bank questions are left to suggest for this area.
              </p>
            ) : (
              <div className="space-y-2">
                <h3 className="text-xs font-medium uppercase tracking-wide text-ink-faint">
                  Suggested practice questions
                </h3>
                <ul className="divide-y divide-rule rounded-lg border border-rule bg-paper">
                  {area.practice.map((question) => {
                    const busy = startingKey === question.key;
                    return (
                      <li
                        key={question.key}
                        className="flex flex-wrap items-center justify-between gap-3 px-4 py-3"
                      >
                        <div className="min-w-0 flex-1 space-y-1">
                          <p className="text-sm text-ink">{question.text}</p>
                          <p className="font-mono text-xs text-ink-faint">
                            {INTERVIEW_TYPE_LABELS[question.interview_type]} · {question.topic} ·{" "}
                            {DIFFICULTY_LABELS[question.difficulty]} · answered{" "}
                            {question.times_answered}{" "}
                            {question.times_answered === 1 ? "time" : "times"}
                          </p>
                        </div>
                        <Button
                          type="button"
                          variant="secondary"
                          size="sm"
                          disabled={startingKey !== null}
                          onClick={() => void handlePractiseOne(question.key)}
                        >
                          {busy ? "Starting…" : "Practise this"}
                        </Button>
                      </li>
                    );
                  })}
                </ul>
              </div>
            )}
          </section>
        ))}
      </div>
    </div>
  );
}
