"use client";

import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  INTERVIEWER_SOURCE_LABELS,
  NOTE_SOURCE_LABELS,
  NOTE_STATUS_LABELS,
  isCandidateTurn,
  isInterviewerTurn,
  type CandidateTurn,
  type EvaluationNote,
  type SessionTurn,
} from "@/lib/interview-live";

const NOTE_BADGE_VARIANT: Record<EvaluationNote["status"], "go" | "attn" | "stop" | "wait"> = {
  pass: "go",
  warn: "attn",
  flag: "stop",
  not_measured: "wait",
};

function TurnCorrectionRow({
  turn,
  showNotes,
  onSave,
}: {
  turn: CandidateTurn;
  showNotes: boolean;
  onSave: (seq: number, text: string) => Promise<void>;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(turn.text);
  const [saving, setSaving] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);

  async function handleSave() {
    const trimmed = draft.trim();
    if (!trimmed) {
      setEditError("Correction text cannot be empty.");
      return;
    }
    setSaving(true);
    setEditError(null);
    try {
      await onSave(turn.seq, trimmed);
      setEditing(false);
    } catch (err) {
      setEditError(err instanceof Error ? err.message : "Could not save correction.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-2 border-t border-rule pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-xs text-ink-faint">
          <span className="font-medium text-ink">Your answer</span>
          {turn.corrected ? <Badge variant="default">Corrected</Badge> : null}
          <span className="font-mono">
            {turn.metrics.words} words
            {turn.metrics.words_per_minute !== null
              ? ` · ${Math.round(turn.metrics.words_per_minute)} wpm`
              : ""}
            {turn.metrics.duration_s > 0 ? ` · ${Math.round(turn.metrics.duration_s)}s` : ""}
            {turn.metrics.filler_count > 0 ? ` · ${turn.metrics.filler_count} fillers` : ""}
          </span>
        </div>
        {!editing ? (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              setDraft(turn.text);
              setEditError(null);
              setEditing(true);
            }}
          >
            Correct transcript
          </Button>
        ) : null}
      </div>

      {editing ? (
        <div className="space-y-2">
          <label className="block text-xs text-ink-soft">
            Edit transcript (delivery metrics are preserved)
            <textarea
              rows={3}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              className="mt-1 w-full rounded-lg border border-rule bg-paper px-3 py-2 text-sm text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/45"
            />
          </label>
          {editError ? (
            <p role="alert" className="text-xs text-stop">
              {editError}
            </p>
          ) : null}
          <div className="flex gap-2">
            <Button variant="default" size="sm" disabled={saving} onClick={() => void handleSave()}>
              {saving ? "Saving…" : "Save correction"}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              disabled={saving}
              onClick={() => setEditing(false)}
            >
              Cancel
            </Button>
          </div>
        </div>
      ) : (
        <p className="whitespace-pre-wrap text-sm text-ink-soft">{turn.text}</p>
      )}

      {showNotes && turn.notes.length > 0 ? (
        <ul className="space-y-1.5 pt-1">
          {turn.notes.map((note, idx) => (
            <li
              key={idx}
              className="aside flex flex-wrap items-baseline gap-2 text-xs text-ink-soft"
            >
              <Badge variant={NOTE_BADGE_VARIANT[note.status]}>
                {NOTE_STATUS_LABELS[note.status]}
              </Badge>
              <span className="font-mono text-ink-faint">
                {NOTE_SOURCE_LABELS[note.source]} · {note.category}
              </span>
              <span className="text-ink">{note.detail}</span>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

export function TranscriptPanel({
  turns,
  showNotes,
  onCorrectTurn,
}: {
  turns: readonly SessionTurn[];
  showNotes: boolean;
  onCorrectTurn: (seq: number, text: string) => Promise<void>;
}) {
  if (turns.length === 0) return null;

  return (
    <section className="desk-card space-y-4">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-base font-medium text-ink">Transcript</h2>
        <span className="font-mono text-xs text-ink-faint">
          {turns.length} {turns.length === 1 ? "turn" : "turns"}
        </span>
      </div>
      <div className="space-y-4">
        {turns.map((turn) => {
          if (isInterviewerTurn(turn)) {
            return (
              <div
                key={`i-${turn.seq}`}
                className="space-y-1 border-t border-rule pt-3 first:border-t-0 first:pt-0"
              >
                <div className="flex flex-wrap items-center gap-2 text-xs text-ink-faint">
                  <span className="font-medium text-ink">Interviewer</span>
                  {turn.source === "posting" ? (
                    <Badge variant="attn">{INTERVIEWER_SOURCE_LABELS.posting}</Badge>
                  ) : null}
                  <span className="font-mono">
                    {turn.kind} · {turn.topic} · {turn.difficulty}
                  </span>
                </div>
                <p className="text-sm text-ink">{turn.text}</p>
              </div>
            );
          }
          if (isCandidateTurn(turn)) {
            return (
              <TurnCorrectionRow
                key={`c-${turn.seq}`}
                turn={turn}
                showNotes={showNotes}
                onSave={onCorrectTurn}
              />
            );
          }
          return null;
        })}
      </div>
    </section>
  );
}
