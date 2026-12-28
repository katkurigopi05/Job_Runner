"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { MAX_ANSWER_CHARS } from "@/lib/anyjob-api";

export function AnswerBox({ heard, canAnswer, onSend }: {
  heard: string;
  canAnswer: boolean;
  onSend: (text: string) => void;
}) {
  const [text, setText] = useState("");
  const canSend = canAnswer && (text.trim() !== "" || heard !== "");

  function send() {
    if (!canSend) return;
    onSend(text.trim());
    setText("");
  }

  return (
    <form className="space-y-3" onSubmit={(event) => { event.preventDefault(); send(); }}>
      {heard ? <p className="text-sm text-ink"><span className="text-ink-soft">Heard so far: </span>{heard}</p> : null}
      <label className="block text-sm font-medium text-ink">
        Your answer
        <textarea rows={3} maxLength={MAX_ANSWER_CHARS} value={text} aria-describedby="any-job-answer-hint"
          className="mt-1 w-full rounded-lg border border-rule bg-paper px-3 py-2 text-base font-normal text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/45"
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
            event.preventDefault();
            send();
          }} />
      </label>
      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" variant="default" size="lg" disabled={!canSend}>Send</Button>
        <p id="any-job-answer-hint" className="text-xs text-ink-soft">
          Type here, or turn the microphone on and talk. What you type is added to what was heard.
        </p>
      </div>
    </form>
  );
}
