"use client";

import { useSyncExternalStore } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { JobSnapshot } from "@/lib/anyjob-api";
import type { AnyJobTalk, TalkView } from "@/lib/anyjob-talk";
import { AnswerBox } from "./answer-box";
import { Transcript } from "./transcript";

const STATUS: Record<TalkView["status"], string> = {
  listening: "Your turn",
  thinking: "The interviewer is thinking",
  speaking: "The interviewer is speaking",
  finished: "Practice finished",
};

function jobLine({ title, level, employer, round, minutes }: JobSnapshot): string {
  const job = [level, title].filter(Boolean).join(" ");
  return `${employer ? `${job} at ${employer}` : job}, ${round}, ${minutes} minutes`;
}

export function TalkPanel({ talk, isChanging, showingResults, onEnd, onChangeJob }: {
  talk: AnyJobTalk;
  isChanging: boolean;
  showingResults: boolean;
  onEnd: () => void;
  onChangeJob: () => void;
}) {
  const view = useSyncExternalStore(talk.subscribe, talk.getView, talk.getView);
  const { snapshot, role_map: roleMap, detail } = view.session;
  const isFinished = view.status === "finished";
  const hasFailedToOpen = view.error !== null && !view.canAnswer && !isFinished;

  return (
    <section className="desk-card space-y-5" aria-labelledby="any-job-talk">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <h2 id="any-job-talk" className="text-base font-medium text-ink">{jobLine(snapshot)}</h2>
          <p className="text-sm text-ink-soft">
            {snapshot.basis === "title_only" ? "General practice for this title: no description was given. " : ""}
            {roleMap ? `Skills it looks at: ${roleMap.skills.map(({ name }) => name).join(", ")}.` : detail}
          </p>
          {snapshot.unknowns.length > 0 ? (
            <p className="text-sm text-ink-soft">Not known: {snapshot.unknowns.join("; ")}</p>
          ) : null}
        </div>
        <Badge>Practice only</Badge>
      </div>

      <Transcript exchanges={view.exchanges} />

      {view.error ? <p role="alert" className="text-sm text-stop">{view.error}</p> : null}
      <p role="status" className="text-sm font-medium text-ink">{hasFailedToOpen ? "Not started" : STATUS[view.status]}</p>

      {hasFailedToOpen ? (
        <Button variant="default" size="lg" onClick={() => talk.open()}>Try again</Button>
      ) : null}
      {isFinished ? null : (
        <AnswerBox heard={view.heard} canAnswer={view.canAnswer} onSend={(text) => talk.answer(text)} />
      )}

      <div className="flex flex-wrap gap-3">
        {isFinished ? null : (
          <Button variant="outline" aria-pressed={view.isMicOn}
            onClick={() => (view.isMicOn ? talk.stopMicrophone() : void talk.startMicrophone())}>
            {view.isMicOn ? "Turn the microphone off" : "Turn the microphone on"}
          </Button>
        )}
        {showingResults ? null : <Button variant="outline" onClick={onEnd}>End practice</Button>}
        <Button variant="outline" aria-expanded={isChanging} onClick={onChangeJob}>Change the job</Button>
      </div>
    </section>
  );
}
