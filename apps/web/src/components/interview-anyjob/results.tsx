"use client";

import { useEffect, useRef } from "react";
import { Button } from "@/components/ui/button";
import type { ReportView } from "@/lib/anyjob-report";

type ScoredView = Exclude<ReportView, { state: "taught" }>;

export function Results({ view, onRetry, onPractiseAgain }: {
  view: ScoredView;
  onRetry: () => void;
  onPractiseAgain: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);

  const notCovered = view.state === "ready" || view.state === "not_enough" ? view.notCovered : [];
  return (
    <section className="desk-card space-y-4 text-ink" aria-labelledby="any-job-results">
      <h2 id="any-job-results" ref={heading} tabIndex={-1} className="text-lg font-semibold">Practice results</h2>
      <div role="status">
        {view.state === "ready" ? (
          <>
            <p className="font-semibold">{view.score}</p>
            <p className="text-sm text-ink-soft">{view.disclaimer}</p>
          </>
        ) : view.message}
      </div>

      {view.state === "ready" ? (
        <>
          {view.criticalMissed.length ? (
            <div className="space-y-1">
              <h3 className="font-semibold">Critical skills missed</h3>
              <ul className="list-disc pl-5">
                {view.criticalMissed.map((skill) => <li key={skill}>{skill}</li>)}
              </ul>
            </div>
          ) : null}
          <div className="space-y-3">
            <h3 className="font-semibold">Skills shown in your answers</h3>
            {view.skills.map((skill) => (
              <div key={skill.skill} className="space-y-1">
                <h4 className="font-medium">{skill.skill} · {skill.level}</h4>
                <blockquote className="pl-4 text-ink-soft">“{skill.quote}”</blockquote>
                <p>{skill.why}</p>
                <p><strong>Try next time</strong> {skill.next_step}</p>
              </div>
            ))}
          </div>
        </>
      ) : null}

      {notCovered.length ? (
        <div className="space-y-1">
          <h3 className="font-semibold">Not covered in this practice. These don&apos;t count against you.</h3>
          <ul className="list-disc pl-5">
            {notCovered.map((skill) => <li key={skill}>{skill}</li>)}
          </ul>
        </div>
      ) : null}

      {view.state !== "judging" ? (
        <div className="flex flex-wrap gap-3">
          {view.state === "failed" ? <Button onClick={onRetry}>Try again</Button> : null}
          <Button variant="outline" onClick={onPractiseAgain}>Practise again</Button>
        </div>
      ) : null}
    </section>
  );
}
