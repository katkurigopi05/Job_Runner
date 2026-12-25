"use client";

import { useCallback, useEffect, useRef, useState, type Dispatch } from "react";
import type { CompanionSource, CreateCompanionSource } from "@/lib/companion-source";
import type { CompanionEvent } from "@/lib/companion-state";

/** What the panel shows of the source. In this page's memory only. */
export interface Sound {
  name: string;
  /** 0 to 1. */
  level: number;
  words: string;
}

const SILENT: Sound = { name: "", level: 0, words: "" };

/** The one source this page may have open. Leaving the page, in any way, stops it. */
export function useListening(createSource: CreateCompanionSource, dispatch: Dispatch<CompanionEvent>) {
  const source = useRef<CompanionSource | null>(null);
  const [sound, setSound] = useState(SILENT);

  const stop = useCallback(() => {
    if (!source.current) return;
    source.current.stop();
    source.current = null;
    setSound(SILENT);
    dispatch({ type: "source", state: "off", detail: "" });
  }, [dispatch]);

  /** Call it straight from the press: the browser opens its picker for nothing less. */
  const start = useCallback((sessionId: string) => {
    source.current?.stop();
    setSound(SILENT);
    const created = createSource(sessionId);
    source.current = created;
    void created.start({
      onState: (state, detail) => dispatch({ type: "source", state, detail }),
      onSource: (name) => setSound((now) => ({ ...now, name })),
      onLevel: (level) => setSound((now) => ({ ...now, level })),
      onWords: (words) => setSound((now) => ({ ...now, words })),
      onQuestion: (text) => dispatch({ type: "heard", text }),
    });
  }, [createSource, dispatch]);

  const pause = useCallback(() => source.current?.pause(), []);
  const resume = useCallback(() => source.current?.resume(), []);

  // Closing the tab or going elsewhere unmounts nothing.
  useEffect(() => {
    window.addEventListener("pagehide", stop);
    return () => {
      window.removeEventListener("pagehide", stop);
      stop();
    };
  }, [stop]);

  return { sound, start, pause, resume, stop };
}
