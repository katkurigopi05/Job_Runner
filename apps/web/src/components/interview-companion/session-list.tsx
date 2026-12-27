"use client";

import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { deleteCompanion, listCompanions, type CompanionList, type CompanionSummary } from "@/lib/companion";
import type { InitialRead } from "@/lib/interview-page-data";
import { deskDateTime } from "@/lib/text";
import { DeleteButton } from "./delete-button";

const titleOf = (item: CompanionSummary) =>
  [item.role, item.company].filter(Boolean).join(" at ") || "Role not recorded";

function Rows({ title, items, onOpen, onDelete }: {
  title: string;
  items: CompanionSummary[];
  onOpen: (id: string) => void;
  onDelete: (id: string) => void;
}) {
  if (items.length === 0) return null;
  return (
    <section className="desk-card space-y-3">
      <h2 className="text-base font-medium text-ink">{title}</h2>
      <ul className="divide-y divide-rule-soft">
        {items.map((item) => (
          <li key={item.id} className="flex flex-wrap items-center justify-between gap-3 py-3">
            <div className="text-sm">
              <p className="text-ink">{titleOf(item)}</p>
              <p className="text-ink-soft">
                {deskDateTime(item.created_at)}, {item.questions} {item.questions === 1 ? "question" : "questions"}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button aria-label={`Open: ${titleOf(item)}, ${deskDateTime(item.created_at)}`} onClick={() => onOpen(item.id)}>
                Open
              </Button>
              <DeleteButton label="Delete" describes={`${titleOf(item)}, ${deskDateTime(item.created_at)}`}
                onDelete={() => onDelete(item.id)} />
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function CompanionSessions({ initial, onOpen }: {
  initial?: InitialRead<CompanionList>;
  onOpen: (id: string) => void;
}) {
  const [list, setList] = useState<CompanionList | null>(initial?.data ?? null);
  const [error, setError] = useState<string | null>(initial?.error ?? null);

  const load = useCallback(async () => {
    try {
      setList(await listCompanions());
      setError(null);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not load your sessions.");
    }
  }, []);

  useEffect(() => {
    if (!initial) void load();
  }, [initial, load]);

  async function remove(id: string) {
    try {
      await deleteCompanion(id);
      await load();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not delete the session.");
    }
  }

  return (
    <>
      {error ? <p role="alert" className="text-sm text-stop">{error}</p> : null}
      <Rows title="Open, not saved" items={list?.unsaved ?? []} onOpen={onOpen} onDelete={(id) => void remove(id)} />
      <Rows title="Saved on this Mac" items={list?.saved ?? []} onOpen={onOpen} onDelete={(id) => void remove(id)} />
    </>
  );
}
