"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { jobName, memoryApi, type Memory } from "@/lib/anyjob-memory";
import { RememberedJobDetails } from "./remembered-job";
import { SavedPractices } from "./saved-practices";

const FIELD =
  "mt-1 w-full rounded-lg border border-rule bg-paper px-3 py-2 text-sm text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/45";

export function DailyPanel({ busy, onStart }: { busy: boolean; onStart: (jobKey: string) => void }) {
  const [memory, setMemory] = useState<Memory | null>(null);
  const [chosen, setChosen] = useState("");
  const [isPending, setIsPending] = useState(false);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    const lifetime = new AbortController();
    void memoryApi.read(lifetime.signal).then(setMemory).catch(() => {
      if (!lifetime.signal.aborted) setError("Your earlier practices could not be loaded.");
    });
    return () => lifetime.abort();
  }, [refresh]);

  async function change(work: () => Promise<void>, failure: string) {
    setIsPending(true);
    setError("");
    try {
      await work();
      setRefresh((value) => value + 1);
    } catch {
      setError(failure);
    } finally {
      setIsPending(false);
    }
  }

  function deletePractice(id: string) {
    if (!window.confirm("Delete this practice and what it showed?")) return;
    void change(() => memoryApi.deletePractice(id), "The practice could not be deleted.");
  }

  function forget(key: string) {
    if (!window.confirm("Delete every practice for this job? Its exams stay.")) return;
    void change(() => memoryApi.forgetJob(key), "The practices could not be deleted.");
  }

  const jobs = memory?.jobs ?? [];
  const job = jobs.find(({ key }) => key === chosen) ?? jobs[0];
  const disabled = busy || isPending;
  return (
    <section className="desk-card mb-6 space-y-4 text-ink" aria-labelledby="todays-practice">
      <h2 id="todays-practice" className="font-semibold">Today’s practice</h2>
      {error ? <p role="alert" className="text-sm text-stop">{error}</p> : null}
      {!memory && !error ? <p role="status">Loading your earlier practices…</p> : null}
      {memory && !job ? (
        <p className="text-sm text-ink-soft">
          Finish a practice below first. What you showed is remembered, and comes back here a few days later.
        </p>
      ) : null}
      {jobs.length > 1 ? (
        <label className="block text-sm">
          Job
          <select className={FIELD} value={job?.key} onChange={(event) => setChosen(event.target.value)}>
            {jobs.map((one) => <option key={one.key} value={one.key}>{jobName(one)}</option>)}
          </select>
        </label>
      ) : null}
      {job ? (
        <>
          <p className="text-sm text-ink-soft">
            {jobs.length === 1 ? `${jobName(job)}. ` : ""}
            {job.today.length === 1 ? "One question" : `${job.today.length} questions`}, 5 to 10 minutes. No score.
          </p>
          <ol className="list-decimal space-y-2 pl-5" aria-label="Today’s questions">
            {job.today.map(({ skill, why }) => (
              <li key={skill}>
                <span className="font-medium">{skill}</span>
                <span className="block text-sm text-ink-soft">{why}</span>
              </li>
            ))}
          </ol>
          <Button disabled={disabled} onClick={() => onStart(job.key)}>Start today’s practice</Button>
          <RememberedJobDetails key={job.key} job={job} disabled={disabled} onForget={() => forget(job.key)}
            onDate={(day) => void change(
              () => memoryApi.setInterviewDate(job.key, day), "The interview date could not be saved.",
            )} />
        </>
      ) : null}
      {memory ? <SavedPractices memory={memory} disabled={disabled} onDelete={deletePractice} /> : null}
    </section>
  );
}
