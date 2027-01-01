"use client";

import { useState } from "react";
import { Download } from "lucide-react";

type Look = "blue" | "plain";

const LOOKS: readonly Look[] = ["blue", "plain"];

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
 * A PDF built by LaTeX on this machine, in either look.
 *
 * Fetched rather than linked, because a build can be refused (no TinyTeX, a
 * letter the font lacks) and a link would open the error as raw JSON.
 */
export function LatexDownload({ path, subject }: Props) {
  const [building, setBuilding] = useState<Look | null>(null);
  const [said, setSaid] = useState<{ text: string; failed: boolean } | null>(null);

  async function handleDownload(look: Look): Promise<void> {
    setBuilding(look);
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
      setBuilding(null);
    }
  }

  return (
    <span className="inline-flex flex-wrap items-center gap-2 text-xs">
      <span className="text-ink-soft">LaTeX PDF</span>
      {LOOKS.map((look) => (
        <button
          key={look}
          type="button"
          disabled={building !== null}
          onClick={() => void handleDownload(look)}
          aria-label={`Download ${subject} as a ${look} LaTeX PDF`}
          className="inline-flex items-center gap-1 text-ink underline-offset-4 hover:underline focus-visible:underline disabled:text-ink-faint"
        >
          <Download className="h-3 w-3" aria-hidden /> {building === look ? "building" : look}
        </button>
      ))}
      <span role="status" className={said?.failed ? "text-stop" : "text-ink-soft"}>
        {said?.text}
      </span>
    </span>
  );
}
