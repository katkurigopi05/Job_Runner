import { styleNoteOf } from "@/lib/pdf-style";
import type { ResumeLayout } from "@/lib/api";

/** Why a stored résumé is not in the PDF style that was picked. Nothing when it is. */
export function StyleNote({ layout }: { layout: ResumeLayout | null | undefined }) {
  const note = styleNoteOf(layout);
  return note ? (
    <p className="mb-4 max-w-prose border-l-2 border-attn pl-3 text-sm text-ink-soft">{note}</p>
  ) : null;
}
