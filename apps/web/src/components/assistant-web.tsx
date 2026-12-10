"use client";

import { CITATION_LINK, POSTING_LINK } from "@/lib/external";

/**
 * The assistant's web search: the switch that allows it for a Kaggle question,
 * and the pages a reply read. In a file of its own because `assistant.tsx` is
 * kept under 800 lines (`tests/test_assistant_copy_edit.py`).
 */

/** A page the web search read, cited in the reply as [W1], [W2]... */
export interface WebSource {
  title: string;
  url: string;
}

export function isWebPostingReply(provider?: string): boolean {
  return provider === "brave" || provider === "tavily" || provider === "web";
}

/** Whether a Kaggle question may search the web online. */
export function WebSearchSwitch({
  on,
  disabled,
  onToggle,
}: {
  on: boolean;
  disabled: boolean;
  onToggle: () => void;
}) {
  return (
    <div className="flex items-center gap-3 border-b border-rule px-3 py-2">
      <button
        type="button"
        role="switch"
        aria-label="Web search"
        aria-checked={on}
        disabled={disabled}
        onClick={onToggle}
        className="flex min-h-8 items-center gap-2 rounded text-sm text-ink focus-visible:outline-2 disabled:opacity-40"
      >
        <span>Web search</span>
        <span aria-hidden="true" className={`flex h-5 w-9 items-center rounded-full border p-0.5 ${on ? "justify-end border-ink bg-ink" : "justify-start border-ink-soft bg-paper"}`}>
          <span className={`size-3.5 rounded-full ${on ? "bg-paper" : "bg-ink-soft"}`} />
        </span>
        <span className="min-w-5 text-xs">{on ? "On" : "Off"}</span>
      </button>
      <span className="text-xs text-ink-faint">Ask “find 10 data scientist postings from the web”</span>
    </div>
  );
}

/**
 * What the web search said about itself, and the pages it read. Postings found
 * on employer boards open like postings; anything else opens like a citation.
 */
export function WebSources({
  notice,
  sources,
  postings,
}: {
  notice?: string | null;
  sources?: WebSource[];
  postings: boolean;
}) {
  return (
    <>
      {notice && <p className="mt-1 text-xs text-attn">{notice}</p>}
      {!!sources?.length && (
        <ul aria-label="Web sources" className="mt-1 space-y-1 text-xs">
          {sources.map((source, i) => (
            <li key={source.url}>
              <a href={source.url} {...(postings ? POSTING_LINK : CITATION_LINK)} className="underline">
                [W{i + 1}] {source.title}
              </a>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
