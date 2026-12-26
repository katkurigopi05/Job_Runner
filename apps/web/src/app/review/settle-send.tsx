"use client";

import { useState, useTransition } from "react";
import { recordNotSubmitted, recordSubmitted } from "@/app/finish/actions";

const BUTTON =
  "rounded-md px-5 py-2.5 text-label transition-colors disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ink-soft";

/**
 * In place of Approve when a send may already have arrived.
 *
 * Approving would send it a second time if it had, so the API refuses until
 * the owner says which it was. Neither answer sends anything.
 */
export function SettleSend({
  applicationId,
  onSettled,
}: {
  applicationId: string;
  onSettled: () => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();

  const settle = (record: typeof recordSubmitted) =>
    startTransition(async () => {
      setError(null);
      const result = await record(applicationId);
      if (result.ok) onSettled();
      else setError(result.message);
    });

  return (
    <footer className="space-y-4 px-5 py-5">
      <p className="max-w-prose text-sm text-ink-soft">
        Did the employer get it? If it was not sent, you can approve it again after you say so.
      </p>
      <div className="flex flex-wrap items-center gap-4">
        <button
          type="button"
          disabled={pending}
          onClick={() => settle(recordSubmitted)}
          className={`${BUTTON} bg-attn text-on-accent hover:bg-attn/90`}
        >
          It was sent
        </button>
        <button
          type="button"
          disabled={pending}
          onClick={() => settle(recordNotSubmitted)}
          className={`${BUTTON} border border-rule text-ink-soft hover:border-ink-soft hover:text-ink`}
        >
          It was not sent
        </button>
        <p className="text-xs text-ink-faint">
          Jobrunner cannot rule out that a slow request still reaches them after you say this.
        </p>
      </div>
      {error ? (
        <p role="alert" className="text-xs text-stop">
          {error}
        </p>
      ) : null}
    </footer>
  );
}
