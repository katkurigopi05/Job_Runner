"use client";

import { Button } from "@/components/ui/button";
import { modeLabel, PRACTICES_EXPORT_URL, type Memory } from "@/lib/anyjob-memory";

export function SavedPractices({ memory, disabled, onDelete }: {
  memory: Memory;
  disabled: boolean;
  onDelete: (id: string) => void;
}) {
  const { practices, broken } = memory;
  if (!practices.length && !broken.length) return null;
  return (
    <details className="space-y-3 text-sm">
      <summary className="cursor-pointer font-medium text-ink">Saved practices ({practices.length + broken.length})</summary>
      <p className="mt-3 text-ink-soft">
        Finished practices are kept on this computer as text until you delete them, with any résumé
        lines used. No sound is kept. Deleting one also takes back what it showed.
      </p>
      <ul className="space-y-2">
        {practices.map((practice) => (
          <li key={practice.id} className="flex flex-wrap items-center justify-between gap-2">
            <span>
              <time dateTime={practice.ended_at}>{new Date(practice.ended_at).toLocaleDateString()}</time>
              {" · "}{practice.title}{" · "}{modeLabel[practice.mode]}
            </span>
            <Button variant="outline" disabled={disabled} onClick={() => onDelete(practice.id)}>Delete</Button>
          </li>
        ))}
        {broken.map((id) => (
          <li key={id} className="flex flex-wrap items-center justify-between gap-2">
            <span>This saved practice was changed or damaged, so it is not counted.</span>
            <Button variant="outline" disabled={disabled} onClick={() => onDelete(id)}>Delete</Button>
          </li>
        ))}
      </ul>
      {practices.length ? (
        <a href={PRACTICES_EXPORT_URL} download className="font-medium underline underline-offset-4">
          Download all as one file
        </a>
      ) : null}
    </details>
  );
}
