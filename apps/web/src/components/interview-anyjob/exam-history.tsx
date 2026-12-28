"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { BROKEN_EXAM, examApi, readinessLabel, verdict, type ExamList, type SealedExam } from "@/lib/anyjob-exam";
import { ExamResult } from "./exam-panels";

export function ExamHistory({ busy, onRepeat }: { busy: boolean; onRepeat: (id: string) => void }) {
  const [list, setList] = useState<ExamList | null>(null);
  const [selected, setSelected] = useState<SealedExam | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    const lifetime = new AbortController();
    void examApi.list(lifetime.signal).then(setList).catch(() => {
      if (!lifetime.signal.aborted) setError("Earlier exams could not be loaded.");
    });
    return () => lifetime.abort();
  }, [refresh]);

  async function show(id: string) {
    setPending(true);
    setError("");
    setSelected(null);
    try {
      setSelected(await examApi.result(id, new AbortController().signal));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The result could not be opened.");
    } finally {
      setPending(false);
    }
  }

  async function remove(id: string) {
    if (!window.confirm("Delete this exam result?")) return;
    setPending(true);
    setError("");
    try {
      await examApi.delete(id);
      if (selected?.id === id) setSelected(null);
      setRefresh((value) => value + 1);
    } catch {
      setError("The exam could not be deleted.");
    } finally {
      setPending(false);
    }
  }

  const disabled = pending || busy;
  return (
    <section className="desk-card mt-6 space-y-4" aria-labelledby="earlier-exams">
      <h2 id="earlier-exams" className="font-semibold">Earlier exams</h2>
      {error ? <p role="status">{error}</p> : null}
      {!list && !error ? <p role="status">Loading earlier exams…</p> : null}
      {list?.readiness ? (
        <p><strong>{readinessLabel[list.readiness.state]}.</strong> {list.readiness.why} {list.readiness.next_action}</p>
      ) : null}
      {list && !list.exams.length && !list.broken.length ? <p>No earlier exams.</p> : null}
      <ul className="space-y-3">
        {list?.exams.map((exam) => (
          <li key={exam.id} className="space-y-2">
            <p>
              <time dateTime={exam.ended_at}>{new Date(exam.ended_at).toLocaleDateString()}</time>
              {" · "}{exam.title}{" · "}{exam.score === null ? "No score" : `${exam.score} of 100`}
              {" · "}{verdict(exam.passed)}
            </p>
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" disabled={disabled} onClick={() => void show(exam.id)}>Show</Button>
              <Button variant="outline" disabled={disabled} onClick={() => onRepeat(exam.id)}>Take it again</Button>
              <Button variant="outline" disabled={disabled} onClick={() => void remove(exam.id)}>Delete</Button>
            </div>
          </li>
        ))}
        {list?.broken.map((id) => (
          <li key={id} className="space-y-2">
            <p>{BROKEN_EXAM}</p>
            <Button variant="outline" disabled={disabled} onClick={() => void remove(id)}>Delete</Button>
          </li>
        ))}
      </ul>
      {selected ? <ExamResult result={selected} repeatDisabled={disabled} onRepeat={onRepeat} /> : null}
    </section>
  );
}
