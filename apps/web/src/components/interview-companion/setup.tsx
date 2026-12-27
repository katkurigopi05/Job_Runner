"use client";

import { useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  MAX_NOTES_CHARS,
  fetchApplicationOptions,
  fetchCompanionReadiness,
  type ApplicationOption,
  type CompanionCreate,
  type CompanionReadiness,
} from "@/lib/companion";
import type { InitialRead } from "@/lib/interview-page-data";
import { deskDateTime } from "@/lib/text";

const FIELD =
  "mt-1 w-full rounded-lg border border-rule bg-paper px-3 py-2 text-sm text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/45";

const messageOf = (error: unknown) =>
  error instanceof Error ? error.message : "Something went wrong. Try again.";

function useApplications(initial?: InitialRead<ApplicationOption[]>) {
  const [options, setOptions] = useState<ApplicationOption[] | null>(initial?.data ?? null);
  const [error, setError] = useState<string | null>(initial?.error ?? null);
  useEffect(() => {
    if (initial) return;
    const request = new AbortController();
    fetchApplicationOptions(request.signal)
      .then(setOptions)
      .catch((failure: unknown) => {
        if (!request.signal.aborted) setError(messageOf(failure));
      });
    return () => request.abort();
  }, [initial]);
  return { options: initial ? initial.data ?? null : options, error: initial ? initial.error ?? null : error };
}

/** The readiness of the current choice. A changed choice drops the older reply. */
function useReadiness(applicationId: string, planId: string, resumeId: string, initialApplicationId: string,
  initial?: InitialRead<CompanionReadiness>) {
  const initialChoice = !planId && !resumeId && applicationId === initialApplicationId ? initial : undefined;
  const [readiness, setReadiness] = useState<CompanionReadiness | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!applicationId || initialChoice) return;
    const request = new AbortController();
    fetchCompanionReadiness({ applicationId, planId, resumeId }, request.signal)
      .then((found) => {
        setReadiness(found);
        setError(null);
      })
      .catch((failure: unknown) => {
        if (request.signal.aborted) return;
        setReadiness(null);
        setError(messageOf(failure));
      });
    return () => request.abort();
  }, [applicationId, planId, resumeId, initialChoice]);
  if (initialChoice) return { readiness: initialChoice.data ?? null, error: initialChoice.error ?? null };
  const current = readiness?.application_id === applicationId ? readiness : null;
  return { readiness: current, error: applicationId ? error : null };
}

function ReadinessList({ readiness }: { readiness: CompanionReadiness }) {
  return (
    <ul className="divide-y divide-rule-soft" aria-label="Readiness check">
      {readiness.items.map((item) => (
        <li key={item.key} className="flex items-start justify-between gap-4 py-2 text-sm">
          <div>
            <p className="text-ink">{item.label}</p>
            <p className="text-ink-soft">{item.detail}</p>
          </div>
          <Badge variant={item.ready ? "go" : "attn"}>{item.ready ? "Ready" : "Missing"}</Badge>
        </li>
      ))}
    </ul>
  );
}

export function CompanionSetup({ initialApplicationId, starting, onStart, applications: initialApplications, initialReadiness }: {
  applications?: InitialRead<ApplicationOption[]>;
  initialReadiness?: InitialRead<CompanionReadiness>;
  initialApplicationId: string;
  starting: boolean;
  onStart: (body: CompanionCreate) => void;
}) {
  const applications = useApplications(initialApplications);
  const [applicationId, setApplicationId] = useState(initialApplicationId);
  const [planId, setPlanId] = useState("");
  const [resumeId, setResumeId] = useState("");
  const [notes, setNotes] = useState("");
  const [consent, setConsent] = useState(false);
  // Read with the page, for the application it opened on. Any choice after that is read again.
  const [firstReadiness, setFirstReadiness] = useState(initialReadiness);
  const { readiness, error } = useReadiness(applicationId, planId, resumeId, initialApplicationId, firstReadiness);
  const ready = readiness !== null && consent && !starting;

  function chooseApplication(id: string) {
    setFirstReadiness(undefined);
    setApplicationId(id);
    setPlanId("");
    setResumeId("");
  }

  function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!ready) return;
    onStart({
      application_id: applicationId,
      plan_id: planId || null,
      resume_id: resumeId || null,
      notes,
      consent: true,
    });
  }

  return (
    <form onSubmit={submit} className="desk-card space-y-5" aria-labelledby="companion-setup">
      <h2 id="companion-setup" className="text-base font-medium text-ink">Before the call</h2>

      <label className="block text-sm text-ink">
        Application
        <select className={FIELD} value={applicationId} onChange={(e) => chooseApplication(e.target.value)}>
          <option value="">Choose an application</option>
          {(applications.options ?? []).map((option) => (
            <option key={option.id} value={option.id}>{option.label}</option>
          ))}
        </select>
      </label>
      {applications.error ? <p role="alert" className="text-sm text-stop">{applications.error}</p> : null}
      {applications.options?.length === 0 ? (
        <p className="text-sm text-ink-soft">You have no applications yet. The companion works from one.</p>
      ) : null}
      {error ? <p role="alert" className="text-sm text-stop">{error}</p> : null}

      {readiness ? (
        <>
          <p className="text-sm text-ink">
            {[readiness.role, readiness.company].filter(Boolean).join(" at ") || "Role and company not recorded"}
          </p>
          <ReadinessList readiness={readiness} />
          {readiness.resumes.length > 0 ? (
            <label className="block text-sm text-ink">
              Résumé you sent
              <select className={FIELD} value={resumeId} onChange={(e) => setResumeId(e.target.value)}>
                <option value="">Not chosen</option>
                {readiness.resumes.map((item) => (
                  <option key={item.id} value={item.id}>{`v${item.version}, ${deskDateTime(item.created_at)}`}</option>
                ))}
              </select>
            </label>
          ) : null}
          {readiness.plans.length > 1 ? (
            <label className="block text-sm text-ink">
              Prep plan
              <select className={FIELD} value={planId} onChange={(e) => setPlanId(e.target.value)}>
                <option value="">Newest</option>
                {readiness.plans.map((item) => (
                  <option key={item.id} value={item.id}>{deskDateTime(item.created_at)}</option>
                ))}
              </select>
            </label>
          ) : null}
        </>
      ) : null}

      <label className="block text-sm text-ink">
        Notes (optional)
        <textarea className={FIELD} rows={3} maxLength={MAX_NOTES_CHARS} value={notes}
          aria-describedby="companion-notes-hint" onChange={(e) => setNotes(e.target.value)} />
      </label>
      <p id="companion-notes-hint" className="text-xs text-ink-faint">
        Shown beside an outline when they match a question. They never count as evidence.
      </p>

      <label className="flex items-start gap-3 text-sm text-ink">
        <input type="checkbox" className="mt-0.5" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
        <span>This call allows notes and transcription, and I may use help during it.</span>
      </label>

      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" variant="default" size="lg" disabled={!ready} aria-describedby="companion-start-hint">
          {starting ? "Starting…" : "Start session"}
        </Button>
        <p id="companion-start-hint" className="text-xs text-ink-faint">
          {applicationId ? "Tick the box to start." : "Choose an application and tick the box to start."}{" "}
          Nothing is saved unless you choose Save at the end.
        </p>
      </div>
    </form>
  );
}
