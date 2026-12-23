import { Badge } from "@/components/ui/badge";
import {
  LANGUAGE_LABELS,
  RUNNER_LABELS,
  outcomeOf,
  type CaseResult,
  type Language,
  type RunMode,
  type RunResult,
} from "@/lib/interview-coding";

function Stream({ title, text }: { title: string; text: string }) {
  if (!text) return null;
  return (
    <div className="space-y-1">
      <h3 className="text-xs text-ink-faint">{title}</h3>
      <pre
        tabIndex={0}
        aria-label={title}
        className="max-h-60 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-paper-high p-3 text-xs"
      >
        {text}
      </pre>
    </div>
  );
}

function TestList({ tests }: { tests: CaseResult[] }) {
  return (
    <ul className="space-y-2" aria-label="Test results">
      {tests.map((test, index) => (
        <li key={`${index}:${test.name}`} className="text-sm">
          <span className={test.passed ? "text-go" : "text-stop"}>{test.passed ? "Passed" : "Failed"}</span>
          {" "}{test.name}
          {test.message ? (
            <p className="whitespace-pre-wrap break-words font-mono text-xs text-ink-soft">{test.message}</p>
          ) : null}
        </li>
      ))}
    </ul>
  );
}

interface RunOutputProps {
  result: RunResult;
  mode: RunMode;
  language: Language;
}

export function RunOutput({ result, mode, language }: RunOutputProps) {
  const outcome = outcomeOf(result);
  const silent = !result.stdout && !result.stderr;
  return (
    <div className="space-y-4">
      <div role="status" className="space-y-1.5">
        <Badge variant={outcome.ok ? "go" : "stop"}>{outcome.text}</Badge>
        <p className="text-xs text-ink-faint">
          {mode === "submit" ? "Submit" : "Run"} · {LANGUAGE_LABELS[language]} ·{" "}
          {RUNNER_LABELS[result.runner].label} · {result.duration_ms.toLocaleString("en-US")} ms
        </p>
      </div>
      {result.tests?.length ? <TestList tests={result.tests} /> : null}
      <Stream title="Output" text={result.stdout} />
      <Stream title="Errors" text={result.stderr} />
      {result.truncated ? (
        <p className="text-xs text-ink-faint">The output was too long, so the end was cut.</p>
      ) : null}
      {silent ? (
        <p className="text-sm text-ink-soft">
          {/* The API blanks a submit's output: it could print the hidden tests' inputs. */}
          {mode === "submit" ? "Submit does not show output. Use Run to see it." : "The code printed nothing."}
        </p>
      ) : null}
    </div>
  );
}
