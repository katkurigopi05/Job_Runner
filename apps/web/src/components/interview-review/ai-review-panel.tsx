"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import type { RemoteDisclosure } from "@/lib/interview-live";
import {
  REVIEW_PROVIDERS,
  REVIEW_PROVIDER_LABELS,
  feedbackSections,
  fetchReviewDisclosure,
  requestReview,
  type ReviewKind,
  type ReviewProvider,
} from "@/lib/interview-review";

interface AiReviewPanelProps {
  kind: ReviewKind;
  /** What would be reviewed, without the provider; null when nothing can be. */
  request: Readonly<Record<string, unknown>> | null;
  /** Why nothing can be reviewed now, shown instead of sending. */
  blocker: string | null;
  /** Feedback belongs to what was sent: shown only while this key is unchanged. */
  contextKey: string;
}

/**
 * Off on every page load (component state, never saved). Turning it on shows
 * what the chosen provider would receive; nothing is sent until the owner has
 * seen that for this provider and presses Review.
 */
export function AiReviewPanel({ kind, request, blocker, contextKey }: AiReviewPanelProps) {
  const [enabled, setEnabled] = useState(false);
  const [provider, setProvider] = useState<ReviewProvider>("local");
  const [seen, setSeen] = useState<readonly ReviewProvider[]>([]);
  const [sentKey, setSentKey] = useState<string | null>(null);
  const disclosure = useQuery({
    queryKey: ["interview-review", "disclosure", kind],
    queryFn: ({ signal }) => fetchReviewDisclosure(kind, signal),
    enabled,
    staleTime: Infinity,
  });
  const review = useMutation({
    mutationFn: (sent: { body: Readonly<Record<string, unknown>>; provider: ReviewProvider }) =>
      requestReview(kind, sent.body, sent.provider),
  });

  const hasSeen = seen.includes(provider);
  const canSend = enabled && hasSeen && request !== null && !review.isPending;
  const isCurrent = sentKey === contextKey;

  function toggle() {
    if (enabled) review.reset();
    setEnabled(!enabled);
  }

  function send() {
    if (!canSend || request === null) return;
    setSentKey(contextKey);
    review.mutate({ body: request, provider });
  }

  return (
    <section className="desk-card space-y-3" aria-labelledby={`${kind}-review-title`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id={`${kind}-review-title`} className="text-sm font-medium">AI review</h2>
        <ReviewSwitch on={enabled} onToggle={toggle} />
      </div>
      {!enabled ? (
        <p className="text-xs text-ink-faint">Off. Nothing is sent to any model.</p>
      ) : (
        <>
          <ProviderChoice kind={kind} value={provider} onChange={setProvider} />
          {disclosure.isPending ? <p className="text-sm text-ink-faint">Loading what would be sent…</p> : null}
          {disclosure.isError ? (
            <p role="alert" className="text-sm text-stop">
              Could not load what would be sent: {disclosure.error.message}
            </p>
          ) : null}
          {disclosure.data ? (
            <Disclosure
              kind={kind}
              disclosure={disclosure.data[provider]}
              provider={provider}
              acknowledged={hasSeen}
              onAcknowledge={() => setSeen((current) => [...current, provider])}
            />
          ) : null}
          {hasSeen ? (
            <div className="flex flex-wrap items-center gap-2">
              <Button disabled={!canSend} onClick={send}>Review</Button>
              <span className="text-xs text-ink-faint">{review.isPending ? "Reviewing…" : blocker ?? ""}</span>
            </div>
          ) : null}
          <div aria-live="polite" className="space-y-3">
            {isCurrent && review.isError ? (
              <p role="alert" className="text-sm text-stop">The review failed: {review.error.message}</p>
            ) : null}
            {isCurrent && review.data ? <Feedback kind={kind} data={review.data} /> : null}
          </div>
        </>
      )}
    </section>
  );
}

function ReviewSwitch({ on, onToggle }: { on: boolean; onToggle: () => void }) {
  return (
    <button
      type="button"
      role="switch"
      aria-label="AI review"
      aria-checked={on}
      onClick={onToggle}
      className="flex min-h-8 items-center gap-2 rounded text-sm text-ink focus-visible:outline-2"
    >
      <span aria-hidden="true" className={`flex h-5 w-9 items-center rounded-full border p-0.5 ${on ? "justify-end border-ink bg-ink" : "justify-start border-ink-soft bg-paper"}`}>
        <span className={`size-3.5 rounded-full ${on ? "bg-paper" : "bg-ink-soft"}`} />
      </span>
      <span className="min-w-5 text-xs">{on ? "On" : "Off"}</span>
    </button>
  );
}

function ProviderChoice({ kind, value, onChange }: {
  kind: ReviewKind;
  value: ReviewProvider;
  onChange: (next: ReviewProvider) => void;
}) {
  return (
    <fieldset className="space-y-2">
      <legend className="text-xs text-ink-soft">Review with</legend>
      {REVIEW_PROVIDERS.map((name) => (
        <label key={name} className="flex items-start gap-2 text-sm">
          <input
            type="radio"
            name={`${kind}-review-provider`}
            value={name}
            className="mt-1 accent-brand"
            checked={value === name}
            onChange={() => onChange(name)}
          />
          <span>
            {REVIEW_PROVIDER_LABELS[name].label}
            <span className="block text-xs text-ink-faint">{REVIEW_PROVIDER_LABELS[name].detail}</span>
          </span>
        </label>
      ))}
    </fieldset>
  );
}

function Disclosure({ kind, disclosure, provider, acknowledged, onAcknowledge }: {
  kind: ReviewKind;
  disclosure: RemoteDisclosure;
  provider: ReviewProvider;
  acknowledged: boolean;
  onAcknowledge: () => void;
}) {
  const lists = (
    <div className="space-y-2 text-sm">
      <p className="text-xs text-ink-soft">Sent</p>
      <ul className="list-disc space-y-1 pl-5">
        {disclosure.sends.map((line) => <li key={line}>{line}</li>)}
      </ul>
      <p className="text-xs text-ink-soft">Never sent</p>
      <ul className="list-disc space-y-1 pl-5">
        {disclosure.never_sends.map((line) => <li key={line}>{line}</li>)}
      </ul>
    </div>
  );
  if (acknowledged) {
    return (
      <details className="text-sm">
        <summary className="cursor-pointer text-xs text-ink-soft">What is sent</summary>
        {lists}
      </details>
    );
  }
  return (
    <div role="region" aria-label="What the review sends" className="aside space-y-3">
      {lists}
      <Button size="sm" variant="outline" onClick={onAcknowledge}>
        {`Use ${REVIEW_PROVIDER_LABELS[provider].label} for ${kind === "coding" ? "code" : "board"} reviews`}
      </Button>
    </div>
  );
}

function Feedback({ kind, data }: { kind: ReviewKind; data: { feedback: Readonly<Record<string, readonly string[]>> } }) {
  const sections = feedbackSections(kind, data.feedback);
  if (sections.length === 0) return <p className="text-sm text-ink-soft">The model returned no points.</p>;
  return (
    <div role="region" aria-label="Review feedback" className="space-y-3">
      {sections.map((section) => (
        <div key={section.label} className="space-y-1">
          <h3 className="text-xs font-medium text-ink-soft">{section.label}</h3>
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {section.points.map((point, index) => <li key={`${index}-${point}`}>{point}</li>)}
          </ul>
        </div>
      ))}
    </div>
  );
}
