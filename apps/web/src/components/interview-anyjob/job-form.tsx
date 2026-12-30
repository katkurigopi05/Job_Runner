"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { MAX_DESCRIPTION_CHARS, type JobChoice, type Mode } from "@/lib/anyjob-api";
import { LANGUAGES } from "@/lib/anyjob-voice";
import { fetchApplicationOptions, type ApplicationOption } from "@/lib/companion";
import { VoicePicker } from "./voice-picker";

const FIELD =
  "mt-1 w-full rounded-lg border border-rule bg-paper px-3 py-2 text-sm text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/45";
const EMPTY = {
  applicationId: "", title: "", description: "", level: "", employer: "",
  round: "first interview", minutes: "15", language: "English",
};
type Fields = typeof EMPTY;
type Source = "described" | "saved";

function toChoice(mode: Mode, source: Source, fields: Fields): JobChoice {
  const shared = {
    mode,
    level: fields.level.trim(),
    employer: fields.employer.trim(),
    round: (mode !== "learn" && fields.round.trim()) || EMPTY.round,
    minutes: Number(fields.minutes),
    language: fields.language,
  };
  return source === "saved"
    ? { ...shared, application_id: fields.applicationId }
    : { ...shared, title: fields.title.trim(), description: fields.description.trim() };
}

function useApplications(isWanted: boolean) {
  const [options, setOptions] = useState<ApplicationOption[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!isWanted) return;
    const request = new AbortController();
    fetchApplicationOptions(request.signal)
      .then((found) => {
        setOptions(found);
        setError(null);
      })
      .catch(() => {
        if (!request.signal.aborted) setError("Could not load your applications.");
      });
    return () => request.abort();
  }, [isWanted]);
  return { options, error };
}

export function JobForm({ isStarting, isChange, canListen, isExampleShown, onToggleExample, onStart }: {
  isStarting: boolean;
  isChange: boolean;
  canListen: boolean;
  isExampleShown: boolean;
  onToggleExample?: () => void;
  onStart: (job: JobChoice) => void;
}) {
  const [mode, setMode] = useState<Mode>("interview");
  const [source, setSource] = useState<Source>("described");
  const [fields, setFields] = useState<Fields>(EMPTY);
  const applications = useApplications(source === "saved");
  const isReady = source === "saved" ? fields.applicationId !== "" : fields.title.trim() !== "";
  const bind = (name: keyof Fields) => ({
    className: FIELD,
    value: fields[name],
    onChange: (event: { target: { value: string } }) => {
      const { value } = event.target;
      setFields((before) => ({ ...before, [name]: value }));
    },
  });

  function submit(event: React.FormEvent) {
    event.preventDefault();
    if (isReady && !isStarting) onStart(toChoice(mode, source, fields));
  }

  return (
    <form onSubmit={submit} className="desk-card space-y-4" aria-labelledby="any-job-form">
      <h2 id="any-job-form" className="text-base font-medium text-ink">
        {isChange ? "Change the job" : "The job"}
      </h2>
      <fieldset className="flex flex-wrap gap-4 text-sm text-ink">
        <legend className="sr-only">What you want to do</legend>
        <label className="flex items-center gap-2">
          <input type="radio" name="mode" checked={mode === "interview"} onChange={() => setMode("interview")} />
          Interview me
        </label>
        <label className="flex items-center gap-2">
          <input type="radio" name="mode" checked={mode === "learn"} onChange={() => setMode("learn")} />
          Teach me
        </label>
        <label className="flex items-center gap-2">
          <input type="radio" name="mode" checked={mode === "exam"} onChange={() => setMode("exam")}
            aria-describedby="any-job-exam-description" />
          Test me
        </label>
      </fieldset>
      {mode === "learn" ? (
        <p className="text-sm text-ink-soft">
          One skill at a time. You try first, and get a hint or an example if you need one. There is no score.
        </p>
      ) : null}
      <p id="any-job-exam-description" className="text-sm text-ink-soft" hidden={mode !== "exam"}>
        A set exam. No hints, no comments, and a result that cannot be changed.
      </p>
      <fieldset className="flex flex-wrap gap-4 text-sm text-ink">
        <legend className="sr-only">Where the job comes from</legend>
        <label className="flex items-center gap-2">
          <input type="radio" name="source" checked={source === "described"} onChange={() => setSource("described")} />
          Describe a job
        </label>
        <label className="flex items-center gap-2">
          <input type="radio" name="source" checked={source === "saved"} onChange={() => setSource("saved")} />
          Use a saved application
        </label>
      </fieldset>

      {source === "saved" ? (
        <>
          <label className="block text-sm text-ink">
            Application
            <select {...bind("applicationId")}>
              <option value="">Choose an application</option>
              {(applications.options ?? []).map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
            </select>
          </label>
          {applications.error ? <p role="alert" className="text-sm text-stop">{applications.error}</p> : null}
          {applications.options?.length === 0 ? (
            <p className="text-sm text-ink-soft">You have no saved applications. Describe the job instead.</p>
          ) : null}
        </>
      ) : (
        <>
          <label className="block text-sm text-ink">
            Job title
            <input type="text" required maxLength={200} {...bind("title")} />
          </label>
          <label className="block text-sm text-ink">
            Job description
            <textarea rows={6} maxLength={MAX_DESCRIPTION_CHARS} aria-describedby="any-job-description" {...bind("description")} />
          </label>
          <p id="any-job-description" className="text-xs text-ink-soft">
            Paste the posting. Without it, the practice is general for that title.
          </p>
        </>
      )}

      <div className="grid gap-4 sm:grid-cols-2">
        <label className="block text-sm text-ink">
          Level, if you know it
          <input type="text" maxLength={80} {...bind("level")} />
        </label>
        <label className="block text-sm text-ink">
          Employer, if you know it
          <input type="text" maxLength={200} {...bind("employer")} />
        </label>
        {mode !== "learn" ? (
          <label className="block text-sm text-ink">
            Round
            <input type="text" maxLength={200} {...bind("round")} />
          </label>
        ) : null}
        <label className="block text-sm text-ink">
          Minutes
          <input type="number" required min={5} max={120} step={1} {...bind("minutes")} />
        </label>
        <label className="block text-sm text-ink">
          Language
          <select {...bind("language")}>
            {LANGUAGES.map(({ name }) => <option key={name}>{name}</option>)}
          </select>
        </label>
        <VoicePicker className={FIELD} language={fields.language} canListen={canListen} />
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" variant="default" size="lg" disabled={!isReady || isStarting}>
          {isStarting ? "Starting…" : mode === "exam" ? "Prepare the exam" : isChange ? "Start with this job" : "Start practice"}
        </Button>
        {onToggleExample ? (
          <Button type="button" variant="ghost" aria-expanded={isExampleShown} onClick={onToggleExample}>
            {isExampleShown ? "Hide example" : "See an example"}
          </Button>
        ) : null}
        {isChange ? <p className="text-xs text-ink-soft">This ends the current practice. One you have not finished is not saved.</p> : null}
      </div>
    </form>
  );
}
