"use client";

import type { RefObject } from "react";
import { Button } from "@/components/ui/button";
import { MAX_QUESTION_CHARS } from "@/lib/companion";

export function QuestionForm({ boxRef, text, correcting, waiting, heard, onType, onAsk, onCancel, onUseHeard }: {
  boxRef: RefObject<HTMLTextAreaElement | null>;
  text: string;
  correcting: boolean;
  waiting: boolean;
  heard: string | null;
  onType: (text: string) => void;
  onAsk: () => void;
  onCancel: () => void;
  onUseHeard: () => void;
}) {
  const label = correcting ? "Correct the question" : "Question";
  return (
    <form className="desk-card space-y-3" onSubmit={(event) => { event.preventDefault(); onAsk(); }}>
      <label className="block text-sm font-medium text-ink">
        {label}
        <textarea ref={boxRef} rows={3} maxLength={MAX_QUESTION_CHARS} value={text}
          aria-describedby="companion-question-hint"
          className="mt-1 w-full rounded-lg border border-rule bg-paper px-3 py-2 text-base font-normal text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/45"
          onChange={(event) => onType(event.target.value)}
          onKeyDown={(event) => {
            if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
            event.preventDefault();
            onAsk();
          }} />
      </label>
      {heard ? (
        <p className="flex flex-wrap items-center gap-2 text-sm text-ink-soft">
          Heard: {heard} <Button size="sm" onClick={onUseHeard}>Use it</Button>
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" variant="default" size="lg" disabled={!text.trim()}>
          {correcting ? "Suggest again" : "Suggest"}
        </Button>
        {correcting ? <Button variant="outline" size="lg" onClick={onCancel}>Cancel correction</Button> : null}
        <p id="companion-question-hint" className="text-xs text-ink-faint">
          {waiting ? "Looking through your records…" : "Enter suggests. Shift and Enter starts a new line."}
        </p>
      </div>
    </form>
  );
}
