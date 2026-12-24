"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";

const GUARD_KEY = ["fabrication-guard"];

/** The owner's switch for CLAUDE.md §2.1. The API and every worker read it per tailoring. */
export function FabricationGuard() {
  const cache = useQueryClient();
  const guard = useQuery({ queryKey: GUARD_KEY, queryFn: api.fabricationGuard });
  const change = useMutation({
    mutationFn: api.switchFabricationGuard,
    onSuccess: (saved) => cache.setQueryData(GUARD_KEY, saved),
  });
  const state = guard.data;
  const problem = change.error ?? guard.error;

  return (
    <section aria-labelledby="fabrication-guard" className="space-y-3">
      <header className="flex flex-wrap items-end gap-4 border-b border-rule pb-3">
        <div className="max-w-prose">
          <h2 id="fabrication-guard" className="text-xl">Fabrication guard</h2>
          <p className="mt-1 text-sm text-ink-soft">
            Decides what happens when tailoring writes something your résumé does not back.
          </p>
        </div>
        {state ? (
          <button
            type="button"
            role="switch"
            aria-labelledby="fabrication-guard"
            aria-describedby="fabrication-guard-effect"
            aria-checked={state.on}
            disabled={state.fixed || change.isPending}
            onClick={() => change.mutate(!state.on)}
            className="ml-auto flex min-h-8 items-center gap-2 rounded text-sm text-ink focus-visible:outline-2 disabled:opacity-40"
          >
            <span aria-hidden="true" className={`flex h-5 w-9 items-center rounded-full border p-0.5 ${state.on ? "justify-end border-ink bg-ink" : "justify-start border-ink-soft bg-paper"}`}>
              <span className={`size-3.5 rounded-full ${state.on ? "bg-paper" : "bg-ink-soft"}`} />
            </span>
            <span className="min-w-6">{state.on ? "On" : "Off"}</span>
          </button>
        ) : null}
      </header>

      {state ? (
        <div id="fabrication-guard-effect" className="max-w-prose space-y-1 text-sm">
          {state.on ? (
            <p className="text-ink">
              The new wording is refused, and your own line is sent as you wrote it.
            </p>
          ) : (
            <p className="text-attn">
              The new wording is kept and marked unverified on the review screen. Check each of
              those lines before you approve: an employer may ask you about them.
            </p>
          )}
          <p className="text-ink-soft">
            {state.fixed
              ? "The API was started with TAILOR_FABRICATION_GUARD set, so it cannot be switched here. "
              : "A change applies from the next résumé tailored. "}
            Cover letters are always guarded. Work authorization and employment history on a form
            always come from your profile.
          </p>
        </div>
      ) : null}
      {problem ? <p role="alert" className="text-sm text-stop">{problem.message}</p> : null}
    </section>
  );
}
