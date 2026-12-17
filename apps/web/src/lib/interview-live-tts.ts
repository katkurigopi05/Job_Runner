/**
 * Local-only text-to-speech helper built on `window.speechSynthesis`.
 *
 * Privacy rule: only voices with `localService === true` are ever listed or used.
 * Remote / network TTS voices are strictly ignored. When no local voice is
 * available, the caller runs in text-only mode with a visible notice.
 */

export interface LocalVoiceOption {
  voiceURI: string;
  name: string;
  lang: string;
}

export interface SpeakQuestionOptions {
  text: string;
  voiceURI?: string | null;
  rate?: number;
  onStart?: () => void;
  onEnd?: () => void;
  onError?: (reason: string) => void;
}

export interface SpeechHandle {
  spoken: boolean;
  cancel: () => void;
}

function rawLocalVoices(): SpeechSynthesisVoice[] {
  if (typeof window === "undefined" || !("speechSynthesis" in window)) {
    return [];
  }
  try {
    return window.speechSynthesis
      .getVoices()
      .filter((voice) => voice && voice.localService === true);
  } catch {
    return [];
  }
}

export function getLocalVoices(): LocalVoiceOption[] {
  return rawLocalVoices().map((voice) => ({
    voiceURI: voice.voiceURI,
    name: voice.name,
    lang: voice.lang,
  }));
}

export function pickDefaultLocalVoiceURI(voices: readonly LocalVoiceOption[]): string {
  if (voices.length === 0) return "";
  const english = voices.find((v) => /^en([-_]|$)/i.test(v.lang));
  return (english ?? voices[0]).voiceURI;
}

export function subscribeLocalVoices(
  onChange: (voices: LocalVoiceOption[]) => void,
): () => void {
  onChange(getLocalVoices());
  if (typeof window === "undefined" || !("speechSynthesis" in window)) {
    return () => {};
  }
  const synth = window.speechSynthesis;
  const handler = () => onChange(getLocalVoices());
  if (typeof synth.addEventListener === "function") {
    synth.addEventListener("voiceschanged", handler);
    return () => synth.removeEventListener("voiceschanged", handler);
  }
  const prev = synth.onvoiceschanged;
  synth.onvoiceschanged = handler;
  return () => {
    if (synth.onvoiceschanged === handler) {
      synth.onvoiceschanged = prev;
    }
  };
}

export function cancelLocalSpeech(): void {
  if (typeof window === "undefined" || !("speechSynthesis" in window)) return;
  try {
    window.speechSynthesis.cancel();
  } catch {
    // Ignore cancellation failures in environments without an audio sink.
  }
}

export function speakLocalQuestion(options: SpeakQuestionOptions): SpeechHandle {
  if (
    typeof window === "undefined" ||
    !("speechSynthesis" in window) ||
    typeof SpeechSynthesisUtterance === "undefined"
  ) {
    return { spoken: false, cancel: () => {} };
  }

  const localVoices = rawLocalVoices();
  if (localVoices.length === 0) {
    return { spoken: false, cancel: () => {} };
  }

  const chosen =
    (options.voiceURI
      ? localVoices.find((v) => v.voiceURI === options.voiceURI)
      : undefined) ??
    localVoices.find((v) => /^en([-_]|$)/i.test(v.lang)) ??
    localVoices[0];

  if (!chosen || chosen.localService !== true) {
    return { spoken: false, cancel: () => {} };
  }

  const synth = window.speechSynthesis;
  let finished = false;
  let cancelled = false;

  const finish = () => {
    if (finished) return;
    finished = true;
    options.onEnd?.();
  };

  try {
    synth.cancel();
  } catch {
    // Proceed even if prior cancel is a no-op.
  }

  const utterance = new SpeechSynthesisUtterance(options.text);
  utterance.voice = chosen;
  utterance.lang = chosen.lang || "en-US";
  const clampedRate =
    typeof options.rate === "number" && Number.isFinite(options.rate)
      ? Math.min(2, Math.max(0.5, options.rate))
      : 1;
  utterance.rate = clampedRate;

  utterance.onstart = () => {
    if (!cancelled) options.onStart?.();
  };
  utterance.onend = () => {
    if (!cancelled) finish();
  };
  utterance.onerror = (event) => {
    if (cancelled) return;
    const reason =
      event && typeof event === "object" && "error" in event
        ? String((event as { error?: unknown }).error ?? "speech_error")
        : "speech_error";
    if (reason === "canceled" || reason === "interrupted") return;
    finished = true;
    options.onError?.(reason);
  };

  try {
    synth.speak(utterance);
  } catch {
    return {
      spoken: false,
      cancel: () => {},
    };
  }

  return {
    spoken: true,
    cancel: () => {
      if (finished) return;
      cancelled = true;
      finished = true;
      cancelLocalSpeech();
    },
  };
}
