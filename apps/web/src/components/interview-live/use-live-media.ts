"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchReadiness,
  type Readiness,
  type SetupApplicationOption,
  type SetupResumeOption,
} from "@/lib/interview-live";
import {
  LiveAudioController,
  listAudioInputDevices,
  startLocalCameraPreview,
  stopMediaStream,
  type AudioDeviceOption,
} from "@/lib/interview-live-audio";
import {
  cancelLocalSpeech,
  pickDefaultLocalVoiceURI,
  subscribeLocalVoices,
  type LocalVoiceOption,
  type SpeechHandle,
} from "@/lib/interview-live-tts";

const WAVEFORM_BARS = 32;

// Boolean flag only ("1") for reload recovery; holds no audio, transcript, or résumé content.
export function markAudioSent(sessionId: string, answerId: string): void {
  try {
    sessionStorage.setItem(`jobrunner:interview-live:audio-sent:${sessionId}:${answerId}`, "1");
  } catch {
    // Session storage may be unavailable in restricted profiles.
  }
}

export function readAudioSentFlag(sessionId: string, answerId: string | null): boolean {
  if (!answerId) return false;
  try {
    return (
      sessionStorage.getItem(`jobrunner:interview-live:audio-sent:${sessionId}:${answerId}`) === "1"
    );
  } catch {
    return false;
  }
}

export function clearAudioSentFlag(sessionId: string, answerId: string | null): void {
  if (!answerId) return;
  try {
    sessionStorage.removeItem(`jobrunner:interview-live:audio-sent:${sessionId}:${answerId}`);
  } catch {
    // Ignore storage cleanup errors.
  }
}

interface RawApplication {
  id: string;
  url: string;
  ats?: string | null;
  status?: string;
}

interface RawCandidate {
  id: string;
}

interface RawResume {
  id: string;
  version: number;
  is_default: boolean;
}

async function fetchSetupOptions(): Promise<{
  applications: SetupApplicationOption[];
  resumes: SetupResumeOption[];
}> {
  const [appsRes, candRes] = await Promise.all([
    fetch("/api/applications", { cache: "no-store" }).catch(() => null),
    fetch("/api/candidates", { cache: "no-store" }).catch(() => null),
  ]);

  const applications: SetupApplicationOption[] = [];
  if (appsRes?.ok) {
    const rawApps = (await appsRes.json().catch(() => [])) as RawApplication[];
    if (Array.isArray(rawApps)) {
      for (const app of rawApps) {
        if (!app?.id) continue;
        let label = app.url || app.id;
        try {
          const parsed = new URL(app.url);
          const slug = parsed.pathname.split("/").filter(Boolean).slice(-2).join("/");
          label = slug ? `${parsed.hostname} / ${slug}` : parsed.hostname;
        } catch {
          // Keep raw URL string as fallback label.
        }
        applications.push({ id: app.id, label });
      }
    }
  }

  const resumes: SetupResumeOption[] = [];
  if (candRes?.ok) {
    const rawCands = (await candRes.json().catch(() => [])) as RawCandidate[];
    const candidateId = Array.isArray(rawCands) ? rawCands[0]?.id : null;
    if (candidateId) {
      const resumesRes = await fetch(
        `/api/resumes?candidate_id=${encodeURIComponent(candidateId)}`,
        { cache: "no-store" },
      ).catch(() => null);
      if (resumesRes?.ok) {
        const rawResumes = (await resumesRes.json().catch(() => [])) as RawResume[];
        if (Array.isArray(rawResumes)) {
          for (const item of rawResumes) {
            if (!item?.id) continue;
            resumes.push({
              id: item.id,
              label: `v${item.version}${item.is_default ? " · default" : ""}`,
              isDefault: Boolean(item.is_default),
            });
          }
        }
      }
    }
  }

  return { applications, resumes };
}

export function useSetupData() {
  const [readiness, setReadiness] = useState<Readiness | null>(null);
  const [readinessLoading, setReadinessLoading] = useState<boolean>(true);
  const [readinessError, setReadinessError] = useState<string | null>(null);
  const [applications, setApplications] = useState<SetupApplicationOption[]>([]);
  const [resumes, setResumes] = useState<SetupResumeOption[]>([]);

  useEffect(() => {
    let active = true;
    setReadinessLoading(true);
    void fetchReadiness()
      .then((data) => {
        if (!active) return;
        setReadiness(data);
        setReadinessError(null);
      })
      .catch((err) => {
        if (!active) return;
        setReadinessError(
          err instanceof Error ? err.message : "Could not load interview readiness.",
        );
      })
      .finally(() => {
        if (active) setReadinessLoading(false);
      });

    void fetchSetupOptions().then((opts) => {
      if (!active) return;
      setApplications(opts.applications);
      setResumes(opts.resumes);
    });

    return () => {
      active = false;
    };
  }, []);

  return { readiness, readinessLoading, readinessError, applications, resumes };
}

export function useLiveMedia(phaseKey: string) {
  const [localVoices, setLocalVoices] = useState<LocalVoiceOption[]>([]);
  const localVoicesRef = useRef<LocalVoiceOption[]>([]);
  localVoicesRef.current = localVoices;

  const [selectedVoiceURI, setSelectedVoiceURI] = useState<string>("");
  const selectedVoiceURIRef = useRef<string>("");
  selectedVoiceURIRef.current = selectedVoiceURI;

  const [speechRate, setSpeechRate] = useState<number>(1.0);
  const speechRateRef = useRef<number>(1.0);
  speechRateRef.current = speechRate;

  const [devices, setDevices] = useState<AudioDeviceOption[]>([]);
  const [selectedDeviceId, setSelectedDeviceId] = useState<string>("");
  const selectedDeviceIdRef = useRef<string>("");
  selectedDeviceIdRef.current = selectedDeviceId;

  const [micTestActive, setMicTestActive] = useState<boolean>(false);
  const [micTestLevel, setMicTestLevel] = useState<number>(0);
  const [micTestSpeaking, setMicTestSpeaking] = useState<boolean>(false);
  const [micTestError, setMicTestError] = useState<string | null>(null);

  const [waveform, setWaveform] = useState<number[]>(() => Array(WAVEFORM_BARS).fill(0));
  const [micSpeaking, setMicSpeaking] = useState<boolean>(false);
  const [micCalibrating, setMicCalibrating] = useState<boolean>(false);

  const [cameraEnabled, setCameraEnabled] = useState<boolean>(false);
  const [cameraError, setCameraError] = useState<string | null>(null);
  const [cameraStream, setCameraStream] = useState<MediaStream | null>(null);
  const cameraVideoRef = useRef<HTMLVideoElement | null>(null);
  const cameraStreamRef = useRef<MediaStream | null>(null);

  const audioRef = useRef<LiveAudioController | null>(null);
  const speechHandleRef = useRef<SpeechHandle | null>(null);

  const getAudioController = useCallback(() => {
    if (!audioRef.current) {
      audioRef.current = new LiveAudioController();
    }
    return audioRef.current;
  }, []);

  const cancelActiveSpeech = useCallback(() => {
    speechHandleRef.current?.cancel();
    speechHandleRef.current = null;
    cancelLocalSpeech();
  }, []);

  const stopCamera = useCallback(() => {
    stopMediaStream(cameraStreamRef.current, cameraVideoRef.current);
    cameraStreamRef.current = null;
    setCameraStream(null);
  }, []);

  const handleToggleCamera = useCallback(
    async (enabled: boolean) => {
      setCameraError(null);
      if (!enabled) {
        stopCamera();
        setCameraEnabled(false);
        return;
      }
      setCameraEnabled(true);
      try {
        const stream = await startLocalCameraPreview(cameraVideoRef.current);
        cameraStreamRef.current = stream;
        setCameraStream(stream);
      } catch (err) {
        stopCamera();
        setCameraEnabled(false);
        setCameraError(
          err instanceof Error ? err.message : "Could not open local camera preview.",
        );
      }
    },
    [stopCamera],
  );

  useEffect(() => {
    if (cameraEnabled && cameraStream && cameraVideoRef.current) {
      if (cameraVideoRef.current.srcObject !== cameraStream) {
        cameraVideoRef.current.srcObject = cameraStream;
        void cameraVideoRef.current.play().catch(() => undefined);
      }
    }
  }, [cameraEnabled, cameraStream, phaseKey]);

  const refreshDevices = useCallback(async () => {
    const found = await listAudioInputDevices();
    if (found.length > 0) setDevices(found);
  }, []);

  useEffect(() => {
    let active = true;
    void listAudioInputDevices().then((found) => {
      if (active) setDevices(found);
    });
    const unsubVoices = subscribeLocalVoices((voices) => {
      if (!active) return;
      setLocalVoices(voices);
      setSelectedVoiceURI((prev) => {
        if (prev && voices.some((v) => v.voiceURI === prev)) return prev;
        return pickDefaultLocalVoiceURI(voices);
      });
    });
    return () => {
      active = false;
      unsubVoices();
    };
  }, []);

  const handleToggleMicTest = useCallback(async () => {
    setMicTestError(null);
    const controller = getAudioController();
    if (micTestActive) {
      await controller.stop();
      setMicTestActive(false);
      setMicTestLevel(0);
      setMicTestSpeaking(false);
      return;
    }
    try {
      await controller.start({
        deviceId: selectedDeviceIdRef.current || undefined,
        onLevel: (sample) => {
          setMicTestLevel(sample.rms);
          setMicTestSpeaking(sample.speaking);
        },
      });
      controller.setMode("idle");
      setMicTestActive(true);
      await refreshDevices();
    } catch (err) {
      setMicTestActive(false);
      setMicTestError(
        err instanceof Error ? err.message : "Could not open microphone for testing.",
      );
    }
  }, [getAudioController, micTestActive, refreshDevices]);

  const pushWaveformSample = useCallback((rms: number, speaking: boolean, calibrating: boolean) => {
    setMicSpeaking(speaking);
    setMicCalibrating(calibrating);
    setWaveform((prev) => {
      const next = prev.slice(1);
      next.push(rms);
      return next;
    });
  }, []);

  const stopMicTest = useCallback(async () => {
    setMicTestActive(false);
    setMicTestLevel(0);
    setMicTestSpeaking(false);
    await audioRef.current?.stop();
  }, []);

  return {
    localVoices,
    localVoicesRef,
    selectedVoiceURI,
    selectedVoiceURIRef,
    setSelectedVoiceURI,
    speechRate,
    speechRateRef,
    setSpeechRate,
    devices,
    selectedDeviceId,
    selectedDeviceIdRef,
    setSelectedDeviceId,
    refreshDevices,
    micTestActive,
    micTestLevel,
    micTestSpeaking,
    micTestError,
    handleToggleMicTest,
    stopMicTest,
    waveform,
    micSpeaking,
    micCalibrating,
    pushWaveformSample,
    cameraEnabled,
    cameraError,
    cameraVideoRef,
    handleToggleCamera,
    stopCamera,
    audioRef,
    speechHandleRef,
    getAudioController,
    cancelActiveSpeech,
  };
}
