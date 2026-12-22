import { useQuery } from "@tanstack/react-query";
import { LANGUAGE_LABELS, RUNNER_LABELS, fetchAttempts } from "@/lib/interview-coding";
import { deskDateTime } from "@/lib/text";

export const ATTEMPTS_KEY = ["interview-coding", "attempts"] as const;

export function AttemptHistory({ problemId }: { problemId: string }) {
  const attempts = useQuery({
    queryKey: [...ATTEMPTS_KEY, problemId],
    queryFn: ({ signal }) => fetchAttempts(problemId, signal),
  });

  return (
    <section className="desk-card space-y-3" aria-labelledby="attempts-title">
      <h2 id="attempts-title" className="text-sm font-medium">Attempts</h2>
      {attempts.isPending ? <p className="text-sm text-ink-faint">Loading attempts…</p> : null}
      {attempts.isError ? (
        <p role="alert" className="text-sm text-stop">Could not load attempts: {attempts.error.message}</p>
      ) : null}
      {attempts.data?.length === 0 ? (
        <p className="text-sm text-ink-soft">No attempts at this problem yet.</p>
      ) : null}
      {attempts.data?.length ? (
        <ul className="max-h-72 space-y-3 overflow-auto" aria-label="Past attempts" tabIndex={0}>
          {attempts.data.map((attempt) => (
            <li key={attempt.id} className="text-sm">
              <p>
                {attempt.mode === "submit" ? "Submit" : "Run"}
                {attempt.passed !== null && attempt.total !== null
                  ? `: ${attempt.passed} of ${attempt.total} passed`
                  : ": no test results"}
              </p>
              <p className="text-xs text-ink-faint">
                {LANGUAGE_LABELS[attempt.language]} · {RUNNER_LABELS[attempt.runner].label} ·{" "}
                {deskDateTime(attempt.created_at)}
              </p>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
