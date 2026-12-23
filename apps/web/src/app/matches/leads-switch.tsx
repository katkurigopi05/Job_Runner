import Link from "next/link";
import { updateMatchFilter } from "./filter-query";

/** How many jobs are unchecked leads, and the one filter that shows them. */
export function LeadsSwitch({
  params,
  showing,
  count,
}: {
  params: Record<string, string | string[] | undefined>;
  showing: boolean;
  count: number;
}) {
  if (count === 0 && !showing) return null;
  const current = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (typeof value === "string") current.set(key, value);
  }
  const query = updateMatchFilter(current, "leads", showing ? "" : "true").toString();

  return (
    <p className="text-sm text-ink-soft">
      {showing
        ? "Showing unchecked leads only. You can apply once the employer's page has been read. "
        : `${count.toLocaleString("en-US")} unchecked ${count === 1 ? "lead is" : "leads are"} not in this list. `}
      <Link
        href={query ? `/matches?${query}` : "/matches"}
        className="text-ink underline underline-offset-4"
      >
        {showing ? "Back to checked jobs" : count === 1 ? "Show it" : "Show leads"}
      </Link>
    </p>
  );
}
