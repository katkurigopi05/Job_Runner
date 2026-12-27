"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import { Button } from "@/components/ui/button";
import { playSample, stopSample } from "@/lib/anyjob-voice";
import {
  chooseVoice, getUnknownVoiceChoice, getVoiceChoice, subscribeVoiceChoice,
} from "@/lib/anyjob-voice-choice";

const LABEL = "Interviewer's voice";

export function VoicePicker({ className, language, canListen }: {
  className: string;
  language: string;
  /** False while a sample would talk over the interviewer or into the microphone. */
  canListen: boolean;
}) {
  const { isReady, detail, voices, chosen } = useSyncExternalStore(
    subscribeVoiceChoice, getVoiceChoice, getUnknownVoiceChoice,
  );
  const [hasFailed, setHasFailed] = useState(false);
  useEffect(() => stopSample, []);

  if (!isReady) {
    return (
      <div className="text-sm text-ink">
        {LABEL}
        <p className="mt-1 text-ink-soft">{detail}</p>
      </div>
    );
  }

  function choose(id: string) {
    stopSample();
    setHasFailed(false);
    chooseVoice(id);
  }

  function listen() {
    setHasFailed(false);
    playSample(() => setHasFailed(true));
  }

  return (
    <div className="space-y-1">
      <div className="flex items-end gap-2">
        <label className="block min-w-0 flex-1 text-sm text-ink">
          {LABEL}
          <select className={className} value={chosen} onChange={(event) => choose(event.target.value)}>
            {voices.map(({ id, name, about }) => (
              <option key={id} value={id}>{about ? `${name}: ${about}` : name}</option>
            ))}
          </select>
        </label>
        <Button size="lg" disabled={!canListen} aria-label="Listen to this voice" onClick={listen}>Listen</Button>
      </div>
      {language === "English" ? null : (
        <p className="text-xs text-ink-soft">These voices speak English. In {language}, your Mac&apos;s own voice is used.</p>
      )}
      {hasFailed ? <p role="alert" className="text-sm text-stop">This voice could not be played. Try again.</p> : null}
    </div>
  );
}
