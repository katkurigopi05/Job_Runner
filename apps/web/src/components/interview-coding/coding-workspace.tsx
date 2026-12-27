"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import dynamic from "next/dynamic";
import { useState } from "react";
import { ATTEMPTS_KEY, AttemptHistory } from "@/components/interview-coding/attempt-history";
import { ProblemStatement } from "@/components/interview-coding/problem-statement";
import { RunOutput } from "@/components/interview-coding/run-output";
import { RunnerPicker } from "@/components/interview-coding/runner-picker";
import { AiReviewPanel } from "@/components/interview-review/ai-review-panel";
import { Button } from "@/components/ui/button";
import {
  LANGUAGES,
  LANGUAGE_LABELS,
  MAX_CODE_BYTES,
  codeFor,
  draftKey,
  fetchProblem,
  fetchProblems,
  fetchRunners,
  runBlocker,
  runCode,
  selectedRunner,
  withDraft,
  type Drafts,
  type Language,
  type ProblemOut,
  type ProblemSummary,
  type RunMode,
  type RunnerName,
} from "@/lib/interview-coding";
import { codeReviewBlocker } from "@/lib/interview-review";

const CodeEditor = dynamic(
  () => import("@/components/code-editor").then((module) => module.CodeEditor),
  {
    ssr: false,
    loading: () => (
      <div className="grid h-[28rem] place-items-center rounded-lg border border-rule text-sm text-ink-faint">
        Loading the editor…
      </div>
    ),
  },
);

const RUNNERS_KEY = ["interview-coding", "runners"] as const;

export function CodingWorkspace() {
  const [chosenId, setChosenId] = useState<string | null>(null);
  const problems = useQuery({
    queryKey: ["interview-coding", "problems"],
    queryFn: ({ signal }) => fetchProblems(signal),
  });
  const problemId = chosenId ?? problems.data?.[0]?.id ?? null;
  const problem = useQuery({
    queryKey: ["interview-coding", "problem", problemId],
    queryFn: ({ signal }) => fetchProblem(problemId ?? "", signal),
    enabled: problemId !== null,
  });
  const loadError = problems.error ?? problem.error;

  return (
    <div className="space-y-5">
      {problems.data?.length ? (
        <ProblemPicker problems={problems.data} value={problemId ?? ""} onChange={setChosenId} />
      ) : null}
      {problems.data?.length === 0 ? (
        <p className="desk-card text-ink-soft">There are no coding problems yet.</p>
      ) : null}
      {loadError ? (
        <div role="alert" className="aside aside-stop space-y-2 text-sm">
          <p>Could not load the problem: {loadError.message}</p>
          <Button size="sm" onClick={() => void (problems.error ? problems : problem).refetch()}>
            Try again
          </Button>
        </div>
      ) : null}
      {!loadError && (problems.isPending || (problemId !== null && problem.isPending)) ? (
        <p className="text-sm text-ink-faint">Loading the problem…</p>
      ) : null}
      <ProblemWorkspace problem={problem.data} />
    </div>
  );
}

const PROBLEM_CATEGORIES = [
  "Arrays & Hashing",
  "Two Pointers",
  "Sliding Window",
  "Stack",
  "Binary Search",
  "Linked List",
  "Trees",
  "Tries",
  "Heap / Priority Queue",
  "Backtracking",
  "Graphs",
  "Advanced Graphs",
  "1-D Dynamic Programming",
  "2-D Dynamic Programming",
  "Greedy",
  "Intervals",
  "Math & Geometry",
  "Bit Manipulation",
];

const MORE_PRACTICE = "More practice";

function ProblemPicker({ problems, value, onChange }: {
  problems: ProblemSummary[];
  value: string;
  onChange: (id: string) => void;
}) {
  const groups = new Map<string, ProblemSummary[]>(
    PROBLEM_CATEGORIES.map((category) => [category, []]),
  );
  const morePractice: ProblemSummary[] = [];
  for (const problem of problems) {
    (groups.get(problem.category ?? "") ?? morePractice).push(problem);
  }
  groups.set(MORE_PRACTICE, morePractice);

  return (
    <div className="flex max-w-md flex-col gap-1">
      <label htmlFor="coding-problem" className="text-xs text-ink-soft">Problem</label>
      <select
        id="coding-problem"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className="rounded-lg border border-rule bg-paper px-3 py-2 text-sm text-ink"
      >
        {Array.from(groups, ([category, group]) => group.length === 0 ? null : (
          <optgroup key={category} label={category}>
            {group.map((problem) => (
              <option key={problem.id} value={problem.id}>
                {`${problem.title} (${problem.difficulty})`}
              </option>
            ))}
          </optgroup>
        ))}
      </select>
    </div>
  );
}

/** Stays mounted while a problem loads, so drafts of the other problems survive. */
function ProblemWorkspace({ problem }: { problem: ProblemOut | undefined }) {
  const queryClient = useQueryClient();
  const [language, setLanguage] = useState<Language>("python");
  const [drafts, setDrafts] = useState<Drafts>({});
  const [chosenRunner, setChosenRunner] = useState<RunnerName | null>(null);
  const runners = useQuery({ queryKey: RUNNERS_KEY, queryFn: ({ signal }) => fetchRunners(signal) });
  const run = useMutation({
    mutationFn: runCode,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ATTEMPTS_KEY }),
    // A runner can stop after the page asked about it; show its state now.
    onError: () => queryClient.invalidateQueries({ queryKey: RUNNERS_KEY }),
  });

  const runner = selectedRunner(runners.data?.runners ?? [], chosenRunner);
  // Keep the first default: a later status refresh must not move the selection.
  if (chosenRunner === null && runner) setChosenRunner(runner.name);

  if (!problem) return null;

  const code = codeFor(drafts, problem, language);
  const blocker = runners.data ? runBlocker(code, runner) : null;
  const disabled = run.isPending || !runner || blocker !== null;
  // A result belongs to the problem and language that were sent, not to whatever is open now.
  const sent = run.variables;
  const isShown = sent?.problem_id === problem.id && sent.language === language;
  const reviewBlocker = codeReviewBlocker(code, MAX_CODE_BYTES);

  function start(mode: RunMode) {
    if (!problem || !runner) return;
    run.mutate({ language, code, problem_id: problem.id, mode, runner: runner.name });
  }

  return (
    <>
      <ProblemStatement problem={problem} />
      <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <section className="desk-card space-y-4" aria-label="Your solution">
          <LanguageSwitch value={language} onChange={setLanguage} />
          <CodeEditor
            key={draftKey(problem.id, language)}
            value={code}
            language={language}
            label={`${LANGUAGE_LABELS[language]} code`}
            onChange={(next) => setDrafts((current) => withDraft(current, problem.id, language, next))}
          />
          <p className="text-xs text-ink-faint">Tab indents. Press Escape, then Tab, to leave the editor.</p>
          {runners.isPending ? <p className="text-sm text-ink-faint">Checking the runners…</p> : null}
          {runners.isError ? (
            <div role="alert" className="aside aside-stop space-y-2 text-sm">
              <p>Could not check the runners: {runners.error.message}</p>
              <Button size="sm" onClick={() => void runners.refetch()}>Try again</Button>
            </div>
          ) : null}
          {runners.data ? (
            <RunnerPicker
              runners={runners.data.runners}
              selected={runner?.name}
              checking={runners.isFetching}
              onSelect={setChosenRunner}
              onCheckAgain={() => void runners.refetch()}
            />
          ) : null}
          <div className="flex flex-wrap items-center gap-2">
            <Button disabled={disabled} onClick={() => start("run")}>Run</Button>
            <Button variant="default" disabled={disabled} onClick={() => start("submit")}>Submit</Button>
            <span className="text-xs text-ink-faint">
              {run.isPending ? "Running…" : "Submit also runs the hidden tests."}
            </span>
          </div>
          {blocker ? <p className="text-sm text-ink-soft">{blocker}</p> : null}
        </section>
        <div className="space-y-5">
          <section className="desk-card space-y-3" aria-labelledby="result-title">
            <h2 id="result-title" className="text-sm font-medium">Result</h2>
            {isShown && run.isError ? (
              <p role="alert" className="text-sm text-stop">The code did not run: {run.error.message}</p>
            ) : null}
            {isShown && run.data ? (
              <RunOutput result={run.data} mode={sent.mode} language={sent.language} />
            ) : null}
            {!isShown || run.isPending ? (
              <p className="text-sm text-ink-soft">
                {isShown ? "Running…" : "Run your code to see its output and tests here."}
              </p>
            ) : null}
          </section>
          <AiReviewPanel
            kind="coding"
            request={reviewBlocker ? null : { problem_id: problem.id, language, code }}
            blocker={reviewBlocker}
            contextKey={draftKey(problem.id, language)}
          />
          <AttemptHistory problemId={problem.id} />
        </div>
      </div>
    </>
  );
}

function LanguageSwitch({ value, onChange }: { value: Language; onChange: (next: Language) => void }) {
  return (
    <div role="group" aria-label="Language" className="layout-switch">
      {LANGUAGES.map((language) => (
        <button
          key={language}
          type="button"
          className="layout-choice"
          aria-pressed={value === language}
          onClick={() => onChange(language)}
        >
          {LANGUAGE_LABELS[language]}
        </button>
      ))}
    </div>
  );
}
