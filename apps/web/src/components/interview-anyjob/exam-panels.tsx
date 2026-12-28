"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import { Button } from "@/components/ui/button";
import { clockText, endLabel, faultLabel, secondsRemaining, verdict, type ExamBrief, type SealedExam } from "@/lib/anyjob-exam";
import { reportView } from "@/lib/anyjob-report";
import type { AnyJobTalk } from "@/lib/anyjob-talk";
import { AnswerBox } from "./answer-box";
import { Results } from "./results";
import { Transcript } from "./transcript";

export function ExamRules({ brief, busy, onStart }: { brief: ExamBrief; busy: boolean; onStart: () => void }) {
  return (
    <section className="desk-card space-y-4" aria-labelledby="exam-rules">
      <h2 id="exam-rules" className="font-semibold">Before the exam</h2>
      <p>{brief.minutes} minutes. The pass mark is {brief.pass_mark} of 100.</p>
      <h3 className="font-medium">Skills and weights</h3>
      <ul className="list-disc pl-5">
        {brief.skills.map((skill) => (
          <li key={skill.name}>{skill.name} · {skill.weight}{skill.is_must_pass ? " · must pass" : ""}</li>
        ))}
      </ul>
      <h3 className="font-medium">Rules</h3>
      <ul className="list-disc pl-5">{brief.rules.map((rule, index) => <li key={index}>{rule}</li>)}</ul>
      <Button disabled={busy} onClick={onStart}>Start the exam</Button>
    </section>
  );
}

export function ExamClock({ seconds, readAt, running, onTime }: {
  seconds: number; readAt: number; running: boolean; onTime: () => void;
}) {
  const [now, setNow] = useState(readAt);
  const left = secondsRemaining(seconds, readAt, running ? now : readAt);
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => setNow(performance.now()), 250);
    return () => window.clearInterval(timer);
  }, [running]);
  useEffect(() => {
    if (running && left === 0) onTime();
  }, [left, onTime, running]);
  return <p role="timer" aria-label="Time left" className="font-semibold">Time left {clockText(left)}</p>;
}

export function ExamTalk({ talk }: { talk: AnyJobTalk }) {
  const view = useSyncExternalStore(talk.subscribe, talk.getView, talk.getView);
  const listening = view.status === "listening";
  const status = listening ? "Your turn" : view.status === "speaking" ? "The examiner is speaking" : "Waiting for the examiner";
  return (
    <>
      <Transcript exchanges={view.exchanges.map((exchange) => ({ ...exchange, because: "", skillId: null }))} speaker="Examiner" />
      <p role="status">{status}</p>
      {view.status === "finished" ? null : (
        <>
          <AnswerBox heard={view.heard} canAnswer={view.canAnswer && listening} onSend={(text) => talk.answer(text)} />
          <Button variant="outline" aria-pressed={view.isMicOn}
            onClick={() => (view.isMicOn ? talk.stopMicrophone() : void talk.startMicrophone())}>
            {view.isMicOn ? "Turn the microphone off" : "Turn the microphone on"}
          </Button>
        </>
      )}
    </>
  );
}

export function ExamResult({ result, repeatDisabled, onRepeat }: { result: SealedExam; repeatDisabled?: boolean; onRepeat: (id: string) => void }) {
  return (
    <Results practiseAgainDisabled={repeatDisabled} view={reportView(result.report, result.spec.rubric.pass_mark)} onPractiseAgain={() => onRepeat(result.id)}
      exam={(
        <div className="space-y-2">
          <p className="font-semibold">{verdict(result.report.passed)}</p>
          <p>{endLabel[result.ended_by]}</p>
          <h3 className="font-medium">Disruptions</h3>
          {result.disruptions.length ? (
            <ul className="list-disc pl-5">
              {result.disruptions.map(({ kind, at_s, lasted_s }, index) => (
                <li key={index}>{faultLabel[kind]} at {clockText(Math.floor(at_s))} · {Math.round(lasted_s)} seconds stopped</li>
              ))}
            </ul>
          ) : <p>None.</p>}
        </div>
      )} />
  );
}
