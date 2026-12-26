"use client";

import { useCallback, useEffect, useId, useState } from "react";
import {
  DEFAULT_DRAFT_PROVIDER,
  type DraftProvider,
  type FollowupOut,
  type ThreadOut,
  createApplicationFollowup,
  fetchApplicationFollowups,
  fetchApplicationThread,
  formatDaysSinceContact,
  formatDraftProvider,
  formatFollowupDate,
  sortDraftsNewestFirst,
} from "@/lib/career-followups";

export function RecruiterPanel({
  applicationId,
  role,
  company,
  onClose,
}: {
  applicationId: string;
  role: string;
  company: string;
  onClose: () => void;
}) {
  const providerGroupName = useId();
  const [thread, setThread] = useState<ThreadOut | null>(null);
  const [drafts, setDrafts] = useState<FollowupOut[]>([]);
  const [activeDraftId, setActiveDraftId] = useState<string | null>(null);
  // The owner's wording, by draft. Kept while the panel is open, not saved.
  const [edits, setEdits] = useState<Readonly<Record<string, string>>>({});
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);

  // Local is always preselected on every open, and shareMail is always off by default.
  const [provider, setProvider] = useState<DraftProvider>(DEFAULT_DRAFT_PROVIDER);
  const [shareMail, setShareMail] = useState(false);
  const [drafting, setDrafting] = useState(false);
  const [draftError, setDraftError] = useState<string | null>(null);
  const [copyStatus, setCopyStatus] = useState<"idle" | "copied" | "failed">("idle");

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setLoadError(null);

    Promise.all([
      fetchApplicationThread(applicationId, controller.signal),
      fetchApplicationFollowups(applicationId, controller.signal),
    ])
      .then(([threadData, followupData]) => {
        if (controller.signal.aborted) return;
        const sorted = sortDraftsNewestFirst(followupData);
        setThread(threadData);
        setDrafts(sorted);
        setActiveDraftId((current) =>
          current && sorted.some((item) => item.id === current)
            ? current
            : (sorted[0]?.id ?? null),
        );
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setLoadError(
          error instanceof Error ? error.message : "Could not load recruiter thread.",
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => controller.abort();
  }, [applicationId, reloadNonce]);

  const activeDraft =
    drafts.find((item) => item.id === activeDraftId) ?? drafts[0] ?? null;
  const draftText = activeDraft ? (edits[activeDraft.id] ?? activeDraft.text) : "";

  const handleProviderChange = useCallback((next: DraftProvider) => {
    setProvider(next);
    if (next !== "kaggle") {
      setShareMail(false);
    }
  }, []);

  const handleDraft = useCallback(async () => {
    setDrafting(true);
    setDraftError(null);
    setCopyStatus("idle");
    try {
      const created = await createApplicationFollowup(applicationId, {
        provider,
        share_mail: provider === "kaggle" ? shareMail : false,
      });
      setDrafts((current) =>
        sortDraftsNewestFirst([
          created,
          ...current.filter((item) => item.id !== created.id),
        ]),
      );
      setActiveDraftId(created.id);
    } catch (error: unknown) {
      setDraftError(
        error instanceof Error ? error.message : "Could not create follow-up draft.",
      );
    } finally {
      setDrafting(false);
    }
  }, [applicationId, provider, shareMail]);

  const handleCopy = useCallback(async () => {
    if (!draftText) return;
    try {
      await navigator.clipboard.writeText(draftText);
      setCopyStatus("copied");
    } catch {
      setCopyStatus("failed");
    }
  }, [draftText]);

  return (
    <section
      id={`recruiter-panel-${applicationId}`}
      aria-label={`Recruiter panel for ${role}`}
      className="space-y-5 rounded-lg border border-rule bg-paper p-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-rule pb-3">
        <div>
          <h3 className="text-base font-medium text-ink">Recruiter</h3>
          <p className="mt-0.5 text-xs text-ink-faint">
            {role} · {company}
          </p>
        </div>
        <div className="flex items-center gap-3">
          {thread ? (
            <span className="font-mono text-xs text-ink-soft">
              {formatDaysSinceContact(thread.days_since_last_contact)}
            </span>
          ) : null}
          <button
            type="button"
            onClick={onClose}
            className="rounded border border-rule px-2.5 py-1 text-xs text-ink-soft hover:bg-paper-high focus-visible:outline-2"
          >
            Close
          </button>
        </div>
      </div>

      {loading ? (
        <p role="status" className="text-sm text-ink-faint">
          Loading recruiter thread…
        </p>
      ) : loadError ? (
        <div role="alert" className="space-y-2 rounded border border-stop/40 p-3 text-sm">
          <p className="text-stop">{loadError}</p>
          <button
            type="button"
            onClick={() => setReloadNonce((n) => n + 1)}
            className="rounded border border-rule px-2.5 py-1 text-xs text-ink hover:bg-paper-high"
          >
            Retry
          </button>
        </div>
      ) : (
        <div className="grid gap-6 lg:grid-cols-2">
          <div className="space-y-3">
            <h4 className="text-label text-ink-soft">Thread</h4>
            {!thread || thread.messages.length === 0 ? (
              <p className="text-sm text-ink-faint">
                No recruiter messages recorded for this application yet.
              </p>
            ) : (
              <ul className="divide-y divide-rule rounded border border-rule">
                {thread.messages.map((message, index) => (
                  <li
                    key={`${message.received_at}-${message.from_addr}-${index}`}
                    className="space-y-1 p-3"
                  >
                    <div className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
                      <span className="font-medium text-ink">{message.from_addr}</span>
                      <time
                        dateTime={message.received_at}
                        className="font-mono text-ink-faint"
                      >
                        {formatFollowupDate(message.received_at)}
                      </time>
                    </div>
                    {message.subject ? (
                      <p className="text-sm text-ink">{message.subject}</p>
                    ) : null}
                    {message.classification ? (
                      <p className="text-xs text-ink-soft">
                        {message.classification.replaceAll("_", " ")}
                      </p>
                    ) : null}
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="space-y-4">
            <div className="space-y-3 rounded border border-rule p-3">
              <h4 className="text-label text-ink-soft">Follow-up draft</h4>
              <fieldset className="space-y-2">
                <legend className="text-xs text-ink-soft">Provider</legend>
                <div className="flex flex-wrap items-center gap-4">
                  <label className="inline-flex items-center gap-2 text-sm text-ink">
                    <input
                      type="radio"
                      name={providerGroupName}
                      value="local"
                      checked={provider === "local"}
                      onChange={() => handleProviderChange("local")}
                    />
                    Local
                  </label>
                  <label className="inline-flex items-center gap-2 text-sm text-ink">
                    <input
                      type="radio"
                      name={providerGroupName}
                      value="kaggle"
                      checked={provider === "kaggle"}
                      onChange={() => handleProviderChange("kaggle")}
                    />
                    Kaggle
                  </label>
                </div>
              </fieldset>

              {provider === "kaggle" ? (
                <div className="space-y-1 rounded border border-rule bg-paper-high/40 p-2.5">
                  <label className="inline-flex items-center gap-2 text-sm text-ink">
                    <input
                      type="checkbox"
                      checked={shareMail}
                      onChange={(event) => setShareMail(event.target.checked)}
                    />
                    Share the recruiter&apos;s last message
                  </label>
                  <p className="text-xs text-ink-soft">
                    Sends that recruiter mail to your Kaggle notebook for this draft.
                  </p>
                </div>
              ) : null}

              <div className="flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  onClick={handleDraft}
                  disabled={drafting}
                  className="rounded border border-rule bg-paper-high px-3 py-1.5 text-xs font-medium text-ink hover:bg-paper disabled:opacity-60 focus-visible:outline-2"
                >
                  {drafting ? "Drafting…" : "Draft follow-up"}
                </button>
              </div>

              {draftError ? (
                <p role="alert" className="text-sm text-stop">
                  {draftError}
                </p>
              ) : null}
            </div>

            {activeDraft ? (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <label
                    htmlFor={`followup-draft-${applicationId}`}
                    className="text-label text-ink-soft"
                  >
                    Draft text ({formatDraftProvider(activeDraft.provider)})
                  </label>
                  <div className="flex items-center gap-2">
                    {copyStatus === "copied" ? (
                      <span role="status" className="text-xs text-go">
                        Copied
                      </span>
                    ) : copyStatus === "failed" ? (
                      <span role="alert" className="text-xs text-stop">
                        Copy failed
                      </span>
                    ) : null}
                    <button
                      type="button"
                      onClick={handleCopy}
                      className="rounded border border-rule px-2.5 py-1 text-xs font-medium text-ink hover:bg-paper-high focus-visible:outline-2"
                    >
                      Copy
                    </button>
                  </div>
                </div>
                <p
                  id={`followup-warning-${applicationId}`}
                  className="rounded border border-rule bg-paper-high/40 px-3 py-2 text-xs text-ink"
                >
                  Check before sending: never state your work authorization, work history or
                  pay. A model wrote this and may have invented something.
                </p>
                <textarea
                  id={`followup-draft-${applicationId}`}
                  aria-describedby={`followup-warning-${applicationId}`}
                  rows={5}
                  value={draftText}
                  onChange={(event) => {
                    const text = event.target.value;
                    setEdits((current) => ({ ...current, [activeDraft.id]: text }));
                    setCopyStatus("idle");
                  }}
                  className="w-full rounded border border-rule bg-paper-high/30 p-3 text-sm text-ink"
                />
              </div>
            ) : null}

            <div className="space-y-2">
              <h4 className="text-label text-ink-soft">Earlier drafts</h4>
              {drafts.length === 0 ? (
                <p className="text-xs text-ink-faint">No drafts yet.</p>
              ) : (
                <ul className="divide-y divide-rule rounded border border-rule">
                  {drafts.map((draft) => {
                    const selected = activeDraft?.id === draft.id;
                    return (
                      <li key={draft.id} className="p-2.5">
                        <button
                          type="button"
                          onClick={() => {
                            setActiveDraftId(draft.id);
                            setCopyStatus("idle");
                          }}
                          aria-pressed={selected}
                          className="flex w-full flex-wrap items-baseline justify-between gap-2 text-left text-xs hover:underline"
                        >
                          <span className="font-mono text-ink-soft">
                            {formatFollowupDate(draft.created_at)}
                          </span>
                          <span className="font-medium text-ink">
                            {formatDraftProvider(draft.provider)}
                          </span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
