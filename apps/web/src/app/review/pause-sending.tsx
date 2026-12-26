"use client";

import { useState, useTransition } from "react";
import { setSendingPaused } from "./actions";

/**
 * The switch that stops everything from being sent.
 *
 * It shows the stored state, never the one just asked for: a pause that was not
 * saved must not look like one.
 */
export function PauseSending({
  paused,
  unreadable,
  waiting,
}: {
  paused: boolean;
  /** Paused because the stored settings could not be read, not by the owner. */
  unreadable: boolean;
  waiting: number;
}) {
  const [error, setError] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();

  return (
    <section
      aria-label="Sending"
      className={`rounded-lg border bg-paper-raised px-5 py-4 ${paused ? "border-attn" : "border-rule"}`}
    >
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <button
          type="button"
          role="switch"
          aria-checked={paused}
          disabled={pending}
          onClick={() =>
            startTransition(async () => {
              setError(await setSendingPaused(!paused));
            })
          }
          className="inline-flex items-center gap-3 text-sm text-ink disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ink-soft"
        >
          <span
            aria-hidden="true"
            className={`flex h-5 w-9 items-center rounded-full border px-0.5 ${paused ? "justify-end border-attn bg-attn" : "border-ink-faint"}`}
          >
            <span className={`size-3.5 rounded-full ${paused ? "bg-paper-raised" : "bg-ink-faint"}`} />
          </span>
          Pause sending
        </button>
        <p role="status" className="max-w-prose text-sm text-ink-soft">
          {paused
            ? `Sending is paused${unreadable ? " because its settings could not be read" : ""}. No application starts, and none is sent.${waiting > 0 ? ` ${waiting} waiting.` : ""}`
            : "Sending is on."}
        </p>
      </div>
      {error ? (
        <p role="alert" className="mt-2 text-xs text-stop">
          {error}
        </p>
      ) : null}
    </section>
  );
}
