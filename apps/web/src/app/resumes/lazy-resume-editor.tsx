"use client";

import { useState } from "react";
import { api, type ResumeParsed } from "@/lib/api";
import { ResumeEditor } from "@/components/resume-editor";
import { StyleNote } from "@/components/style-note";

export function LazyResumeEditor({ resumeId }: { resumeId: string }) {
  const [expanded, setExpanded] = useState(false);
  const [status, setStatus] = useState<"idle" | "loading" | "loaded" | "error">("idle");
  const [parsed, setParsed] = useState<ResumeParsed | null>(null);

  async function handleToggle() {
    if (expanded) {
      setExpanded(false);
      return;
    }
    setExpanded(true);
    if (status === "loaded" || status === "loading") return;
    setStatus("loading");
    try {
      const doc = await api.resumeParsed(resumeId);
      setParsed(doc);
      setStatus("loaded");
    } catch {
      setStatus("error");
    }
  }

  return (
    <div className="space-y-4">
      <button
        type="button"
        aria-expanded={expanded}
        onClick={handleToggle}
        className="inline-flex items-center border border-rule px-3.5 py-2 text-xs text-ink transition-colors hover:border-ink"
      >
        {expanded ? "Hide this résumé" : "Show this résumé"}
      </button>

      {expanded && status === "loading" ? (
        <p role="status" className="text-sm text-ink-soft">
          Loading…
        </p>
      ) : null}

      {expanded && status === "loaded" && parsed ? (
        <>
          <StyleNote layout={parsed.layout} />
          <ResumeEditor parsed={parsed} />
        </>
      ) : null}

      {expanded && status === "error" ? (
        <p className="border border-stop/40 bg-stop-soft px-5 py-4 text-sm text-stop">
          This résumé could not be parsed. An ATS will not read it either — re-upload it as
          text-based PDF, DOCX, or TXT rather than a scan.
        </p>
      ) : null}
    </div>
  );
}
