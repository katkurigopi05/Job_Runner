"use client";

import { Button } from "@/components/ui/button";
import { dayText, standingLabel, type RememberedJob } from "@/lib/anyjob-memory";

const DATE_FIELD =
  "mt-1 block rounded-lg border border-rule bg-paper px-3 py-2 text-sm text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/45";

function Skills({ job }: { job: RememberedJob }) {
  return (
    <ul className="space-y-3">
      {job.skills.map((skill) => (
        <li key={skill.name}>
          <span className="font-medium">{skill.name}</span>
          <span className="block text-ink-soft">
            {standingLabel(skill.standing)}
            {skill.times ? `. Practised ${skill.times === 1 ? "once" : `${skill.times} times`}` : ""}
            {skill.due_on ? `. Comes back on ${dayText(skill.due_on)}` : ""}.
          </span>
          {skill.quote ? <span className="block text-ink-soft">You said: “{skill.quote}”</span> : null}
        </li>
      ))}
    </ul>
  );
}

export function RememberedJobDetails({ job, disabled, onDate, onForget }: {
  job: RememberedJob;
  disabled: boolean;
  onDate: (day: string) => void;
  onForget: () => void;
}) {
  return (
    <>
      <label className="block text-sm text-ink">
        Interview date, if you have one
        <input type="date" className={DATE_FIELD} defaultValue={job.interview_on ?? ""} disabled={disabled}
          key={job.interview_on ?? "none"}
          onBlur={(event) => {
            if (event.target.value !== (job.interview_on ?? "")) onDate(event.target.value);
          }} />
        <span className="mt-1 block text-xs text-ink-soft">Every skill then comes back before that day.</span>
      </label>
      <details className="space-y-3 text-sm">
        <summary className="cursor-pointer font-medium text-ink">What is remembered for this job</summary>
        <div className="mt-3 space-y-4">
          <Skills job={job} />
          <Button variant="outline" disabled={disabled} onClick={onForget}>Delete this job’s practices</Button>
        </div>
      </details>
    </>
  );
}
