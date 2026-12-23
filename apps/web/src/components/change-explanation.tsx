"use client";

import { useEffect, useId, useRef, useState } from "react";
import { sourceLabel, type ChangeExplanation } from "@/lib/resume-insights";

const KIND_LABELS: Record<ChangeExplanation["kinds"][number], string> = {
  rephrase: "Rephrased",
  reorder: "Moved",
  emphasis: "Emphasis changed",
  keyword: "Posting terms",
};

/** Why one line of the diff changed. Escape or a click outside closes it. */
export function ChangeExplanationPopover({ explanation }: { explanation: ChangeExplanation }) {
  const [isOpen, setIsOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const panelId = useId();

  useEffect(() => {
    if (!isOpen) return;
    function closeOnEscape(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      setIsOpen(false);
      toggle.current?.focus();
    }
    function closeOutside(event: PointerEvent) {
      if (!root.current?.contains(event.target as Node)) setIsOpen(false);
    }
    document.addEventListener("keydown", closeOnEscape);
    document.addEventListener("pointerdown", closeOutside);
    return () => {
      document.removeEventListener("keydown", closeOnEscape);
      document.removeEventListener("pointerdown", closeOutside);
    };
  }, [isOpen]);

  return (
    <div ref={root} className="relative px-3 pb-2">
      <button
        ref={toggle}
        type="button"
        aria-expanded={isOpen}
        aria-controls={panelId}
        onClick={() => setIsOpen((current) => !current)}
        className="text-xs text-ink-soft underline underline-offset-4 hover:text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ink-soft"
      >
        Why this changed
      </button>
      <div
        id={panelId}
        hidden={!isOpen}
        role="group"
        aria-label="Why this line changed"
        className="absolute left-3 right-3 top-full z-10 max-h-80 max-w-lg space-y-2 overflow-y-auto rounded-lg border border-rule bg-paper-raised p-4 text-sm shadow-lg"
      >
        <p className="text-xs text-ink-soft">
          {explanation.kinds.map((kind) => KIND_LABELS[kind]).join(" · ")}
          {` · fabrication guard ${explanation.guard}`}
        </p>
        {explanation.terms.length === 0 ? (
          <p className="text-ink-soft">No posting term was added to this line.</p>
        ) : (
          <ul className="space-y-3">
            {explanation.terms.map((term, index) => (
              <li key={`${term.term}-${index}`}>
                {term.source ? (
                  <>
                    <p>
                      {term.term} <span className="text-xs text-go">backed</span>
                    </p>
                    <p className="text-xs text-ink-soft">{sourceLabel(term.source)}</p>
                    <p className="quoted mt-1 text-xs break-words">{term.source.excerpt}</p>
                  </>
                ) : (
                  <p className="text-stop">No source backs this: {term.message ?? term.term}</p>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
