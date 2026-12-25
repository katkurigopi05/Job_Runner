"use client";

import { useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { fetchCompanionSpeech } from "@/lib/companion";
import type { CompanionState } from "@/lib/companion-state";
import type { Sound } from "./use-listening";

type Source = CompanionState["source"];

const STATES: Record<Source["state"], { label: string; variant: "default" | "go" | "attn" | "wait" }> = {
  off: { label: "Off", variant: "default" },
  choosing: { label: "Choosing a tab", variant: "wait" },
  listening: { label: "Hearing", variant: "attn" },
  paused: { label: "Not hearing", variant: "wait" },
  lost: { label: "Stopped", variant: "default" },
};

/** The model this Mac lacks, or null. A check that fails says nothing: starting will say why. */
function useMissingModel(sessionId: string): string | null {
  const [missing, setMissing] = useState<string | null>(null);
  useEffect(() => {
    const request = new AbortController();
    fetchCompanionSpeech(sessionId, request.signal)
      .then(({ model, installed }) => setMissing(installed ? null : model))
      .catch(() => undefined);
    return () => request.abort();
  }, [sessionId]);
  return missing;
}

function Meter({ level }: { level: number }) {
  const percent = Math.round(level * 100);
  return (
    <div role="meter" aria-label="Sound level" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}
      className="h-2 w-32 overflow-hidden rounded-full bg-rule-soft">
      <div className="h-full bg-brand transition-[width] duration-300 motion-reduce:transition-none"
        style={{ width: `${percent}%` }} />
    </div>
  );
}

/** Hearing the call's tab. Off until the owner starts it, and typing never depends on it. */
export function ListeningPanel({ sessionId, source, sound, autoHints, onStart, onPause, onResume, onStop, onUseWords, onAutoHints }: {
  sessionId: string;
  source: Source;
  sound: Sound;
  autoHints: boolean;
  onStart: () => void;
  onPause: () => void;
  onResume: () => void;
  onStop: () => void;
  onUseWords: (text: string) => void;
  onAutoHints: (on: boolean) => void;
}) {
  const missing = useMissingModel(sessionId);
  const { state, detail } = source;
  const { label, variant } = STATES[state];
  const isOpen = state === "listening" || state === "paused";
  return (
    <section aria-label="Call sound" className="desk-card space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <h2 className="text-sm font-medium text-ink">Call sound</h2>
          <span role="status"><Badge variant={variant}>{label}</Badge></span>
          {isOpen ? <span className="text-ink-soft">{sound.name}</span> : null}
          {isOpen ? <Meter level={sound.level} /> : null}
        </div>
        <div className="flex flex-wrap gap-2">
          {state === "listening" ? <Button onClick={onPause}>Pause listening</Button> : null}
          {state === "paused" ? <Button onClick={onResume}>Resume listening</Button> : null}
          {isOpen ? <Button onClick={onStop}>Stop listening</Button> : null}
          {state === "choosing" ? <Button onClick={onStop}>Cancel</Button> : null}
          {(state === "off" || state === "lost") && !missing ? <Button onClick={onStart}>Listen to a tab</Button> : null}
        </div>
      </div>

      {detail ? (
        <p role={state === "lost" ? "alert" : undefined} className="text-sm text-ink">
          {detail}{state === "lost" ? " You can still type each question." : ""}
        </p>
      ) : null}
      {missing ? (
        <p className="text-sm text-ink">
          The speech model ({missing}) is not on this Mac, so a call cannot be heard. Type each question instead.
        </p>
      ) : null}
      {state === "off" && !missing ? (
        <p className="text-sm text-ink-soft">
          Your browser asks which tab. Its sound is turned into words on this Mac and is not kept.
        </p>
      ) : null}

      {sound.words ? (
        <p className="flex flex-wrap items-center gap-2 text-sm text-ink-soft">
          Last words: {sound.words} <Button size="sm" onClick={() => onUseWords(sound.words)}>Put in the box</Button>
        </p>
      ) : null}
      {missing ? null : (
        <label className="flex items-start gap-3 text-sm text-ink">
          <input type="checkbox" className="mt-0.5" checked={autoHints} onChange={(e) => onAutoHints(e.target.checked)} />
          <span>Automatic hints: look up each question it hears without waiting for Suggest</span>
        </label>
      )}
    </section>
  );
}
