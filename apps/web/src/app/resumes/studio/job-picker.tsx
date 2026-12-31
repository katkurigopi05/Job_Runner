"use client";

import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import { studioApi, type StudioJob } from "@/lib/studio-api";

/** Finds a job already stored here, so its description is not pasted again. */
export function JobPicker({
  job,
  onPick,
  onClear,
}: {
  job: StudioJob | null;
  onPick: (job: StudioJob) => void;
  onClear: () => void;
}) {
  const [words, setWords] = useState("");
  const search = useMutation({ mutationFn: (text: string) => studioApi.findJobs(text) });
  const load = useMutation({
    mutationFn: (postingId: string) => studioApi.job(postingId),
    onSuccess: (found) => {
      search.reset();
      setWords("");
      onPick(found);
    },
  });
  const error = search.error ?? load.error;

  if (job) {
    return (
      <div className="space-y-1 text-sm">
        <p className="flex flex-wrap items-center gap-3">
          <span>
            For <span className="font-medium">{job.title ?? "an untitled job"}</span>
            {job.company ? ` at ${job.company}` : ""}
          </span>
          <Button size="sm" onClick={onClear}>
            Choose another job
          </Button>
        </p>
        {job.description ? null : (
          <p className="text-xs text-attn">
            This job&rsquo;s description was never saved. Paste it below.
          </p>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-2">
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (words.trim()) search.mutate(words.trim());
        }}
      >
        <label className="grid min-w-0 flex-1 gap-1 text-xs text-ink-soft">
          Find one of your matches
          <input
            type="search"
            className="rounded-[var(--radius)] border border-rule bg-paper px-3 py-1.5 text-sm text-ink"
            placeholder="Company, job title, or both"
            value={words}
            onChange={(event) => setWords(event.target.value)}
          />
        </label>
        <Button type="submit" size="sm" disabled={!words.trim() || search.isPending}>
          {search.isPending ? "Looking…" : "Find"}
        </Button>
      </form>
      {error ? (
        <p className="text-xs text-stop" role="alert">
          {error instanceof ApiError ? error.message : "Could not look that up. Try again."}
        </p>
      ) : null}
      {search.data?.length === 0 ? (
        <p className="text-xs text-ink-soft" role="status">
          No match found. Try other words, or paste the description below.
        </p>
      ) : null}
      {search.data && search.data.length > 0 ? (
        <ul className="divide-y divide-rule-soft rounded-[var(--radius)] border border-rule">
          {search.data.map((found) => (
            <li key={found.posting_id}>
              <button
                type="button"
                className="w-full px-3 py-2 text-left text-sm hover:bg-paper-raised disabled:opacity-50"
                disabled={load.isPending}
                onClick={() => load.mutate(found.posting_id)}
              >
                {found.title ?? "Untitled job"}
                <span className="block truncate text-xs text-ink-faint">
                  {[found.company, found.location, found.has_description ? null : "no saved description"]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
