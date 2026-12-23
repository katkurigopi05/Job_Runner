/** How a saved Studio draft's file is laid out: `ResumeLayout` in the API. */

export type Layout = "standard" | "compact" | "ats";
/** "" follows the `RESUME_LAYOUT` setting. */
export type LayoutChoice = Layout | "";

export const LAYOUTS: { value: LayoutChoice; label: string }[] = [
  { value: "", label: "Your default" },
  { value: "standard", label: "Standard" },
  { value: "compact", label: "Compact (small type)" },
  { value: "ats", label: "ATS-friendly (plain)" },
];

const NAMES: Record<Layout, string> = {
  standard: "standard",
  compact: "compact",
  ats: "ATS-friendly",
};

/** "Saved as v3 in the compact layout." An API older than layouts names none. */
export function savedAs(version: number, layout: Layout | undefined): string {
  return layout ? `Saved as v${version} in the ${NAMES[layout]} layout.` : `Saved as v${version}.`;
}
