"use client";

import { useState, useTransition } from "react";
import { undoDecision } from "./actions";

/** Shown on a job marked "not for me", with the way back. */
export function UndoDecision({ matchId, onUndone }: { matchId: string; onUndone?: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();

  return (
    <div className="mt-3 text-xs text-ink-soft">
      Marked not for me.{" "}
      <button
        type="button"
        disabled={pending}
        onClick={() =>
          startTransition(async () => {
            const problem = await undoDecision(matchId);
            setError(problem);
            if (problem === null) onUndone?.();
          })
        }
        className="underline underline-offset-4 hover:text-ink disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ink-soft"
      >
        {pending ? "Undoing…" : "Undo"}
      </button>
      {error ? (
        <p role="alert" className="mt-1 text-stop">
          {error}
        </p>
      ) : null}
    </div>
  );
}
