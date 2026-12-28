"use client";

import { useEffect, useRef } from "react";
import { Button } from "@/components/ui/button";
import { SavePractice } from "./save-practice";
import type { ReportView } from "@/lib/anyjob-report";

type Lesson = Extract<ReportView, { state: "taught" }>;

export function LessonSummary({ view, onLearnAgain, sessionId }: {
  view: Lesson;
  onLearnAgain: () => void;
  sessionId: string;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);

  return (
    <section className="desk-card space-y-4 text-ink" aria-labelledby="any-job-lesson">
      <h2 id="any-job-lesson" ref={heading} tabIndex={-1} className="text-lg font-semibold">What you practised</h2>
      <p role="status">{view.message}</p>
      {view.groups.map(({ title, skills }) => (
        <div key={title} className="space-y-1">
          <h3 className="font-semibold">{title}</h3>
          <ul className="list-disc pl-5">
            {skills.map(({ skill, note }) => (
              <li key={skill}>
                {skill}
                {note ? <span className="block text-sm text-ink-soft">{note}</span> : null}
              </li>
            ))}
          </ul>
        </div>
      ))}
      <SavePractice sessionId={sessionId} />
      <Button variant="outline" onClick={onLearnAgain}>Learn again</Button>
    </section>
  );
}
