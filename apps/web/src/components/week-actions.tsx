import Link from "next/link";
import type { DigestAction } from "@/lib/api";

/** The week's to-do list, soonest first. Links only: nothing here acts. */
export function WeekActions({ actions }: { actions: DigestAction[] }) {
  if (actions.length === 0) {
    return <p className="text-sm text-ink-soft">Nothing needs you this week.</p>;
  }
  return (
    <ol aria-label="To do this week" className="divide-y divide-rule-soft">
      {actions.map((action) => (
        <li key={action.kind} className="py-3 first:pt-0 last:pb-0">
          <p className="text-sm text-ink">{action.sentence}</p>
          <p className="mt-1 text-xs text-ink-soft">{action.why}</p>
          <Link
            href={action.href}
            className="mt-1 inline-flex min-h-6 items-center text-xs text-ink underline underline-offset-4"
          >
            {action.link_label}
          </Link>
        </li>
      ))}
    </ol>
  );
}
