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

/** What a saved version's layout is called: its label above, without the aside. */
export function layoutName(layout: Layout): string {
  const label = LAYOUTS.find((option) => option.value === layout)?.label ?? layout;
  return label.replace(/ \(.*\)$/, "");
}
