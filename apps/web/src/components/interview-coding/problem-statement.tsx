import { Badge } from "@/components/ui/badge";
import { PROBLEM_DIFFICULTY_LABELS, type ProblemOut } from "@/lib/interview-coding";

export function ProblemStatement({ problem }: { problem: ProblemOut }) {
  return (
    <section className="desk-card space-y-4" aria-labelledby="problem-title">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="problem-title" className="mr-1 text-base font-medium">{problem.title}</h2>
        <Badge>{PROBLEM_DIFFICULTY_LABELS[problem.difficulty]}</Badge>
        {problem.topics.map((topic) => <Badge key={topic}>{topic}</Badge>)}
      </div>
      <p className="max-w-prose whitespace-pre-wrap text-ink-soft">
        {/* Names and values are written between backticks, so every second part is code. */}
        {problem.statement.split("`").map((part, index) =>
          index % 2 === 1 ? <code key={index} className="break-words text-xs text-ink">{part}</code> : part)}
      </p>
      {problem.visible_tests.length > 0 ? (
        <div className="space-y-2">
          <h3 className="text-sm font-medium">Examples</h3>
          <ul className="space-y-1.5">
            {problem.visible_tests.map((test) => (
              <li key={test.name} className="text-sm">
                <span className="text-ink-faint">{test.name}: </span>
                <code className="break-words text-xs">
                  {problem.entrypoint}({test.args.map((arg) => JSON.stringify(arg)).join(", ")})
                  {" → "}{JSON.stringify(test.expected)}
                </code>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}
