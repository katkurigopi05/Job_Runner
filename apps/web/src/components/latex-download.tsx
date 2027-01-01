"use client";

import { useState } from "react";
import { Download } from "lucide-react";
import { LATEX_LOOKS, type LatexLook } from "@/lib/pdf-style";


/** What the server said about a build that did not produce a file. */
async function reasonOf(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { error?: { message?: unknown } };
    if (typeof body.error?.message === "string") return body.error.message;
  } catch {
    // Not JSON: the API is down or restarting, and the status is all there is.
  }
  return `The PDF could not be made (${response.status}).`;
}

function save(file: Blob, name: string): void {
  const address = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = address;
  link.download = name;
  link.click();
  URL.revokeObjectURL(address);
}

type Props = {
  /** The API path that builds the PDF, without `look`. */
  path: string;
  /** What is being downloaded, for a screen reader: "résumé v81". */
  subject: string;
};

/**
 * A PDF built by LaTeX on this machine, in the look picked beside it.
 *
 * Fetched rather than linked, because a build can be refused (no TinyTeX, a
 * letter the font lacks) and a link would open the error as raw JSON.
 */
export function LatexDownload({ path, subject }: Props) {
  const [look, setLook] = useState<LatexLook>("blue");
  const [isBuilding, setIsBuilding] = useState(false);
  const [said, setSaid] = useState<{ text: string; failed: boolean } | null>(null);

  async function handleDownload(): Promise<void> {
    setIsBuilding(true);
    setSaid(null);
    try {
      const response = await fetch(`${path}?look=${look}`);
      if (!response.ok) {
        setSaid({ text: await reasonOf(response), failed: true });
        return;
      }
      const named = /filename="([^"]+)"/.exec(response.headers.get("content-disposition") ?? "");
      save(await response.blob(), named?.[1] ?? `latex_${look}.pdf`);
      const note = response.headers.get("x-latex-note");
      setSaid(note ? { text: note, failed: false } : null);
    } catch {
      setSaid({ text: "The API did not answer, so no PDF was made.", failed: true });
    } finally {
      setIsBuilding(false);
    }
  }

  return (
    <span className="inline-flex flex-wrap items-center gap-2 text-xs">
      <select
        value={look}
        disabled={isBuilding}
        onChange={(event) => setLook(event.target.value as LatexLook)}
        aria-label={`LaTeX look for ${subject}`}
        className="border-b border-rule bg-transparent py-0.5 text-ink"
      >
        {LATEX_LOOKS.map((option) => (
          <option key={option.value} value={option.value}>{option.label}</option>
        ))}
      </select>
      <button
        type="button"
        disabled={isBuilding}
        onClick={() => void handleDownload()}
        aria-label={`Download ${subject} as a LaTeX PDF`}
        className="inline-flex items-center gap-1 text-ink underline-offset-4 hover:underline focus-visible:underline disabled:text-ink-faint"
      >
        <Download className="h-3 w-3" aria-hidden /> {isBuilding ? "building" : "LaTeX PDF"}
      </button>
      <span role="status" className={said?.failed ? "text-stop" : "text-ink-soft"}>
        {said?.text}
      </span>
    </span>
  );
}
