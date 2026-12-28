"use client";

import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import type { ExamplePracticeData } from "@/lib/anyjob-api";
import { initialExample, stepExample } from "@/lib/anyjob-example";
import { reportView } from "@/lib/anyjob-report";
import type { Exchange } from "@/lib/anyjob-talk";
import { createVoice, openSound, type Voice } from "@/lib/anyjob-voice";
import { Results } from "./results";
import { Transcript } from "./transcript";

export function ExamplePractice({ example, canListen }: {
  example: ExamplePracticeData;
  canListen: boolean;
}) {
  const [state, setState] = useState(initialExample);
  const [speechError, setSpeechError] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const voice = useRef<Voice | null>(null);
  useEffect(() => heading.current?.focus(), []);
  useEffect(() => () => {
    voice.current?.cancel();
    voice.current = null;
  }, [canListen]);

  const current = example.turns[state.turnIndex];
  const line = current.turn.text;
  const isInterviewer = current.speaker === "interviewer";
  const exchange: Exchange = {
    revision: state.turnIndex,
    answer: isInterviewer ? "" : line,
    reply: isInterviewer ? line : "",
    because: isInterviewer ? current.turn.because : "",
    step: null,
    skillId: null,
    responseMs: null,
    isAudible: false,
    isTyped: false,
    isCut: false,
  };

  const isAtStart = !state.finished && state.turnIndex === 0;

  function move(action: Parameters<typeof stepExample>[1]) {
    if (action === "back" && isAtStart) return;
    voice.current?.cancel();
    voice.current = null;
    setSpeechError(false);
    setState((before) => stepExample(before, action, example.turns.length));
    if (action === "restart") heading.current?.focus();
  }

  function hear() {
    voice.current?.cancel();
    setSpeechError(false);
    try {
      // Open audio during the click so the selected server voice can play.
      openSound();
    } catch {
      // The browser's speech synthesis can still read the line.
    }
    const speaker = createVoice(example.job.language, {
      onStart: (isAudible) => {
        if (voice.current === speaker) setSpeechError(!isAudible);
      },
      onIdle: () => {
        if (voice.current === speaker) voice.current = null;
      },
    });
    voice.current = speaker;
    speaker.say(line);
  }

  const result = state.finished ? reportView(example.report) : null;
  return (
    <section className="desk-card space-y-4" aria-labelledby="any-job-example-heading">
      <h2 id="any-job-example-heading" ref={heading} tabIndex={-1} className="text-lg font-semibold text-ink">
        Example practice
      </h2>
      <p className="text-sm text-ink-soft">An example with an invented person. The score is not yours.</p>
      <p className="text-sm text-ink">{example.job.title}</p>
      <div aria-live="polite" aria-atomic="true">
        {!state.finished ? (
          <div className="space-y-3">
            <p className="text-sm text-ink-soft">Turn {state.turnIndex + 1} of {example.turns.length}</p>
            <Transcript exchanges={[exchange]} speaker="Interviewer" candidate="Candidate" />
          </div>
        ) : null}
      </div>
      <div className="flex flex-wrap gap-3">
        <Button type="button" variant="outline" aria-disabled={isAtStart}
          onClick={() => move("back")}>Back</Button>
        {!state.finished ? (
          <>
            <Button type="button" variant="outline" onClick={() => move("next")}>
              {state.turnIndex === example.turns.length - 1 ? "See results" : "Next"}
            </Button>
            {isInterviewer ? (
              <Button type="button" variant="ghost" disabled={!canListen} onClick={hear}>Hear it</Button>
            ) : null}
          </>
        ) : null}
      </div>
      {speechError ? <p role="status" className="text-sm text-ink-soft">This line could not be played.</p> : null}
      {result && result.state !== "taught" ? (
        <Results view={result} isExample onPractiseAgain={() => move("restart")} />
      ) : null}
    </section>
  );
}
