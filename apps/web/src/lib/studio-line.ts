/**
 * Changing one line of a Studio draft: the rules the panel follows, kept free
 * of React and of runtime imports so Node can test them.
 */

import type {
  LineAction,
  LineEdit,
  LineProposal,
  LineRequest,
  StudioLine,
  StudioRequest,
  StudioSave,
} from "./studio-api.ts";

export const LINE_ACTIONS: { value: LineAction; label: string }[] = [
  { value: "clearer", label: "Clearer" },
  { value: "shorter", label: "Shorter" },
  { value: "stronger", label: "Stronger" },
  { value: "add_term", label: "Work in a term" },
  { value: "custom", label: "What my note says" },
];

/** `MAX_INSTRUCTION` in `packages/tailor/plan_contract.py`. */
export const MAX_NOTE = 300;

const TAILORED_SECTIONS = ["experience", "projects"];

export type ModelChoice = "configured" | "kaggle";

export const WRITING_MODELS: { value: ModelChoice; label: string }[] = [
  { value: "kaggle", label: "Kaggle GPU (the model loaded in chat)" },
  { value: "configured", label: "Configured tailoring model" },
];

type Lines = Record<string, StudioLine[]>;

export function holdsBullets(section: string): boolean {
  return TAILORED_SECTIONS.includes(section);
}

/** Said before anything is sent. */
export function goesTo(choice: ModelChoice): string {
  const model =
    choice === "kaggle"
      ? "your Kaggle GPU"
      : "the model set for tailoring, which may be a cloud service; if it fails, a model on this computer may be asked";
  return `This line, your note and the job’s terms this line can back go to ${model}. The rest of your résumé and the job description are not sent.`;
}

export function wentTo(sentTo: string[]): string {
  return sentTo.length === 0
    ? "This line was not sent to any model."
    : `This line was sent to ${sentTo.join(", then ")}.`;
}

/** Two actions do what the note says, so an empty one leaves nothing to do. */
export function isMissingNote(action: LineAction, note: string): boolean {
  return (action === "add_term" || action === "custom") && !note.trim();
}

/** What the draft knows of a line in its own section. Null for one the owner typed. */
export function lineIn(
  lines: Lines,
  edits: LineEdit[],
  section: string,
  text: string,
): StudioLine | null {
  const rows = lines[section] ?? [];
  const row = rows.find((line) => line.text === text);
  if (row) return row;
  const replaced = rows.find((line) => line.original === text);
  if (replaced) return { ...replaced, text, origin: "resume", original: null };
  const edit = edits.find((item) => sectionOf(item) === section && item.tailored === text);
  if (!edit) return null;
  return { text, origin: "rewrite", label: "", original: edit.original, line_id: edit.line_id };
}

/** `edits` with `edit` taken in place of `replaced`, the wording on the screen until now. */
export function withEdit(edits: LineEdit[], edit: LineEdit, replaced: string): LineEdit[] {
  const last = edits.find((item) => item.line_id === edit.line_id && item.tailored === replaced);
  return [
    ...edits.filter((item) => item.line_id !== edit.line_id),
    { ...edit, before: { text: replaced, edit: last ?? null } },
  ];
}

type Undoable = LineEdit & Required<Pick<LineEdit, "before">>;

/** The change that made this line, when it can be undone. */
export function undoOf(edits: LineEdit[], section: string, text: string): Undoable | null {
  const edit = edits.find((item) => sectionOf(item) === section && item.tailored === text);
  return edit?.before ? { ...edit, before: edit.before } : null;
}

/** `edits` as they were before `undone`. */
export function withoutEdit(edits: LineEdit[], undone: Undoable): LineEdit[] {
  const others = edits.filter((item) => item.line_id !== undone.line_id);
  return undone.before.edit ? [...others, undone.before.edit] : others;
}

/** The accepted changes the draft still shows. One undone or typed over is not sent. */
export function shownEdits(edits: LineEdit[], sections: Record<string, string[]>): LineEdit[] {
  return edits.filter((item) => sections[sectionOf(item)]?.includes(item.tailored));
}

export function editsToSave(
  edits: LineEdit[],
  sections: Record<string, string[]>,
): NonNullable<StudioSave["line_edits"]> {
  return shownEdits(edits, sections).map(({ line_id, original, tailored }) => ({
    line_id,
    original,
    tailored,
  }));
}

export function answersLine(
  proposal: Pick<LineProposal, "line_id" | "current">,
  line: StudioLine,
): boolean {
  return proposal.line_id === line.line_id && proposal.current === line.text;
}

/** `draft` is the request the draft was made from, whatever is chosen by now. */
export function lineRequest(
  draft: StudioRequest,
  baseResumeId: string,
  choice: ModelChoice,
  line: StudioLine,
  { action, instruction }: { action: LineAction; instruction: string },
): LineRequest {
  return {
    candidate_id: draft.candidate_id,
    profile_id: draft.profile_id,
    base_resume_id: baseResumeId,
    job_description: draft.job_description,
    selected_certification_ids: draft.selected_certification_ids,
    include_internships: draft.include_internships,
    live_code: Boolean(draft.live_code),
    model_provider: choice,
    ask: {
      line_id: line.line_id ?? "",
      current: line.text,
      action,
      instruction: instruction.trim(),
    },
    rewrite: line.original ? { original: line.original, tailored: line.text } : null,
  };
}

function sectionOf(edit: LineEdit): string {
  return edit.line_id.slice(0, edit.line_id.lastIndexOf(":"));
}
