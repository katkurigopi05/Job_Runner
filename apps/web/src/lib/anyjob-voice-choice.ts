/** Which Kokoro voices the server has, and the one the owner picked in this browser. */

import { anyJobApi, type SpeechVoice } from "./anyjob-api.ts";

const STORAGE_KEY = "jobrunner.any-job.voice";
const COULD_NOT_LOAD = "The interviewer's voices could not be loaded, so your Mac's own voice is used.";

export interface VoiceChoice {
  isReady: boolean;
  /** Why there is nothing to choose from. */
  detail: string;
  voices: SpeechVoice[];
  chosen: string;
}

const UNKNOWN: VoiceChoice = { isReady: false, detail: "Checking which voices are here…", voices: [], chosen: "" };

let choice = UNKNOWN;
const listeners = new Set<() => void>();

function publish(changed: Partial<VoiceChoice>): void {
  choice = { ...choice, ...changed };
  listeners.forEach((listener) => listener());
}

function readStored(): string | null {
  try {
    return window.localStorage.getItem(STORAGE_KEY);
  } catch {
    return null; // Storage is switched off: the choice lasts as long as the page.
  }
}

export const getVoiceChoice = (): VoiceChoice => choice;
export const getUnknownVoiceChoice = (): VoiceChoice => UNKNOWN;

export function subscribeVoiceChoice(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export async function loadVoiceChoice(): Promise<void> {
  try {
    const found = await anyJobApi.voices();
    const wanted = [choice.chosen, readStored(), found.default];
    const chosen = wanted.find((id) => found.voices.some((voice) => voice.id === id)) ?? found.voices[0]?.id ?? "";
    publish({ isReady: found.is_ready && chosen !== "", detail: found.detail ?? "", voices: found.voices, chosen });
  } catch {
    publish({ isReady: false, detail: COULD_NOT_LOAD });
  }
}

export function chooseVoice(id: string): void {
  publish({ chosen: id });
  try {
    window.localStorage.setItem(STORAGE_KEY, id);
  } catch {
    // Storage is switched off: the choice lasts as long as the page.
  }
}
