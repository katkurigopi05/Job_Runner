"use client";

import { useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import {
  COACHING_STRIP_INTERVAL_MS,
  COACHING_STRIP_STORAGE_KEY,
  PACE_LABELS,
  formatFillersRate,
  formatWpm,
  initialThrottledLiveState,
  nextThrottledLiveDelivery,
  type LiveDelivery,
  type Pace,
  type ThrottledLiveState,
} from "@/lib/interview-live-insights";

const PACE_VARIANT: Record<Pace, "go" | "attn" | "default"> = {
  good: "go",
  slow: "attn",
  fast: "attn",
  not_measured: "default",
};

export interface LiveCoachingStripProps {
  live: LiveDelivery | null;
  active: boolean;
}

/**
 * Calm live delivery indicator shown while answering in `/interview/live`.
 *
 * Displays only the server-provided `PartialTranscript.live` fields (never
 * computes WPM, filler counts, pace bands, or hints in the browser), updates
 * at most once per second, and hides whenever `live` is null or toggled off.
 */
export function LiveCoachingStrip({ live, active }: LiveCoachingStripProps) {
  const [enabled, setEnabled] = useState<boolean>(true);
  const [throttled, setThrottled] = useState<ThrottledLiveState>(initialThrottledLiveState);
  const stateRef = useRef<ThrottledLiveState>(throttled);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    try {
      const saved = localStorage.getItem(COACHING_STRIP_STORAGE_KEY);
      if (saved === "0") {
        setEnabled(false);
      } else if (saved === "1") {
        setEnabled(true);
      }
    } catch {
      /* Strip still works when browser storage is unavailable. */
    }
  }, []);

  useEffect(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }

    const incoming = active ? live : null;
    const now = Date.now();
    const next = nextThrottledLiveDelivery(
      stateRef.current,
      incoming,
      now,
      enabled,
      COACHING_STRIP_INTERVAL_MS,
    );
    stateRef.current = next;
    setThrottled(next);

    if (enabled && next.pending !== null) {
      const remaining = Math.max(0, COACHING_STRIP_INTERVAL_MS - (now - next.updatedAtMs));
      timerRef.current = setTimeout(() => {
        timerRef.current = null;
        const current = stateRef.current;
        if (current.pending === null) return;
        const flushed = nextThrottledLiveDelivery(
          current,
          current.pending,
          Date.now(),
          true,
          COACHING_STRIP_INTERVAL_MS,
        );
        stateRef.current = flushed;
        setThrottled(flushed);
      }, remaining);
    }

    return () => {
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, [live, active, enabled]);

  function handleToggle() {
    setEnabled((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(COACHING_STRIP_STORAGE_KEY, next ? "1" : "0");
      } catch {
        /* Keep this session's preference. */
      }
      return next;
    });
  }

  const displayed = enabled && active ? throttled.displayed : null;

  return (
    <div className="space-y-1.5" data-testid="live-coaching-controls">
      <div className="flex items-center justify-end">
        <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-ink-soft select-none">
          <input
            type="checkbox"
            checked={enabled}
            onChange={handleToggle}
            className="h-3.5 w-3.5 rounded border-rule accent-brand"
          />
          Live coaching
        </label>
      </div>

      {displayed ? (
        <div
          role="status"
          aria-live="polite"
          aria-label="Live delivery coaching"
          data-testid="live-coaching-strip"
          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rule bg-paper-high px-3 py-2 text-xs text-ink-soft"
        >
          <div className="flex flex-wrap items-center gap-3 tabular-nums">
            <span className="inline-flex items-center gap-1.5">
              <span className="font-mono text-ink" data-testid="live-coaching-wpm">
                {displayed.words_per_minute !== null
                  ? `${formatWpm(displayed.words_per_minute)} WPM`
                  : "— WPM"}
              </span>
              <Badge variant={PACE_VARIANT[displayed.pace]} data-testid="live-coaching-pace">
                {PACE_LABELS[displayed.pace]}
              </Badge>
            </span>

            <span className="font-mono" data-testid="live-coaching-fillers">
              {displayed.filler_count}{" "}
              {displayed.filler_count === 1 ? "filler" : "fillers"}
              {displayed.fillers_per_100_words !== null
                ? ` (${formatFillersRate(displayed.fillers_per_100_words)} / 100w)`
                : ""}
            </span>
          </div>

          {displayed.hint ? (
            <p className="text-xs text-ink" data-testid="live-coaching-hint">
              {displayed.hint}
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
