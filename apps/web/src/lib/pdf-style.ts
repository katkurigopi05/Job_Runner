/** The PDF an employer gets: `PdfStyle` in the API. */

export type LatexLook = "blue" | "plain" | "cv-blue" | "cv-plain";
export type PdfStyle = "standard" | LatexLook;

export interface PdfStyleState {
  style: PdfStyle;
  /** The API was started with the setting, so the page cannot change it. */
  fixed: boolean;
  latex_ready: boolean;
}

/** Why a stored file is not in the style that was picked, when it is not. */
export function styleNoteOf(
  layout: { findings: { code: string; detail: string }[] } | null | undefined,
): string | undefined {
  return layout?.findings.find((finding) => finding.code === "pdf_style")?.detail;
}

export const LATEX_LOOKS: readonly { value: LatexLook; label: string; detail: string }[] = [
  { value: "blue", label: "Blue", detail: "Centered blue name and blue headings." },
  { value: "plain", label: "Plain", detail: "Black, with serifs, name on the left." },
  { value: "cv-blue", label: "CV template, blue", detail: "Larger blue name, the AI Job Search template." },
  { value: "cv-plain", label: "CV template, plain", detail: "The same template in black." },
];

export const PDF_STYLES: readonly { value: PdfStyle; label: string; detail: string }[] = [
  { value: "standard", label: "Standard", detail: "The app's own PDF, made without LaTeX." },
  ...LATEX_LOOKS,
];
