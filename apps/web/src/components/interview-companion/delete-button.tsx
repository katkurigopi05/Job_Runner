"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";

/** Two presses, both reachable by Enter: the confirm button takes the focus. */
export function DeleteButton({ label, describes, disabled = false, onDelete }: {
  label: string;
  /** What goes, for a screen reader and the confirm step. */
  describes: string;
  disabled?: boolean;
  onDelete: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  if (!confirming) {
    return (
      <Button variant="danger" disabled={disabled} aria-label={`${label}: ${describes}`} onClick={() => setConfirming(true)}>
        {label}
      </Button>
    );
  }
  return (
    <span className="inline-flex flex-wrap items-center gap-2" role="group" aria-label={`Delete ${describes}?`}>
      <Button variant="danger" autoFocus disabled={disabled} onClick={() => { setConfirming(false); onDelete(); }}>
        Yes, delete it all
      </Button>
      <Button variant="outline" onClick={() => setConfirming(false)}>Keep</Button>
    </span>
  );
}
