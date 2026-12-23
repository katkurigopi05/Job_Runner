/**
 * Editorial mode: what the page sends for it, and what it does with the answer.
 * Kept free of React and of runtime imports so Node can test it.
 */

import type { LineEdit, LockableSection, StudioPreview, StudioRequest } from "./studio-api.ts";

/** `writing_sample` in `packages/core/schemas_studio.py`. */
export const MAX_SAMPLE = 2000;

export const LOCKABLE_SECTIONS: { value: LockableSection; label: string }[] = [
  { value: "experience", label: "Experience" },
  { value: "projects", label: "Projects" },
];

export interface EditorialChoice {
  isOn: boolean;
  sample: string;
  locked: LockableSection[];
}

export const EDITORIAL_OFF: EditorialChoice = { isOn: false, sample: "", locked: [] };

/** The request's editorial part. Empty with the mode off, so nothing about it is sent. */
export function editorialRequest({
  isOn,
  sample,
  locked,
}: EditorialChoice): Pick<StudioRequest, "editorial" | "writing_sample" | "locked_sections"> {
  return isOn ? { editorial: true, writing_sample: sample.trim(), locked_sections: locked } : {};
}

/**
 * The bullets the editorial pass reworded, as changes to save. They go with the
 * owner's own line changes, because a save judges both by the same checks.
 */
export function editorialEdits(
  preview: Pick<StudioPreview, "bullets" | "lines" | "tailored_by">,
): LineEdit[] {
  const edited = preview.bullets.filter((bullet) => bullet.status === "edited");
  return Object.values(preview.lines).flat().flatMap((line) =>
    line.line_id && edited.some((b) => b.original === line.original && b.tailored === line.text)
      ? [{
          line_id: line.line_id,
          original: line.original ?? "",
          tailored: line.text,
          answered_by: preview.tailored_by,
        }]
      : [],
  );
}
