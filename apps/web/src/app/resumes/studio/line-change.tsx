"use client";

import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import type {
  LineAction,
  LineEdit,
  LineProposal,
  StudioLine,
} from "@/lib/studio-api";
import {
  LINE_ACTIONS,
  MAX_NOTE,
  answersLine,
  goesTo,
  isMissingNote,
  wentTo,
  type ModelChoice,
} from "@/lib/studio-line";
import { place } from "@/lib/studio-plan";
import { WritingModel } from "./writing-model";

export type AskForLine = (
  line: StudioLine,
  wish: { action: LineAction; instruction: string },
  signal: AbortSignal,
) => Promise<LineProposal>;

function whyNot(error: unknown): string {
  return error instanceof ApiError
    ? `${error.message} Your line stays as it is.`
    : "The model could not be reached. Your line stays as it is.";
}

/** The proposal beside the line it would replace. */
function Proposal({
  proposal,
  proposed,
  onUse,
  onKeep,
}: {
  proposal: LineProposal;
  proposed: string;
  onUse: () => void;
  onKeep: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  // The button that asked is gone, so focus goes to what it asked for.
  useEffect(() => heading.current?.focus(), []);
  return (
    <div className="space-y-3">
      <h4
        ref={heading}
        tabIndex={-1}
        className="text-sm font-medium text-ink outline-none"
      >
        A proposed change
      </h4>
      <dl className="grid gap-3 text-sm sm:grid-cols-2">
        <div>
          <dt className="text-xs text-ink-soft">Your line now</dt>
          <dd className="mt-0.5 text-ink">{proposal.current}</dd>
        </div>
        <div>
          <dt className="text-xs text-ink-soft">Proposed</dt>
          <dd className="mt-0.5 text-ink">{proposed}</dd>
        </div>
      </dl>
      <p className="text-xs text-ink-soft">{proposal.reason}</p>
      {proposal.unsupported.length > 0 ? (
        <div className="text-xs text-stop">
          <p className="font-medium">Unverified: your résumé does not back this</p>
          <ul className="list-disc pl-4">
            {proposal.unsupported.map((claim) => (
              <li key={claim}>{claim}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {proposal.sources.length > 0 ? (
        <div className="text-xs text-ink-soft">
          <p className="font-medium">What backs it</p>
          <ul className="list-disc pl-4">
            {proposal.sources.map((source) => (
              <li key={`${source.kind}-${source.ref}-${source.excerpt}`}>
                {place(source)}: “{source.excerpt}”
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <p className="text-xs text-ink-soft">{wentTo(proposal.sent_to)}</p>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="accent" onClick={onUse}>
          Use this line
        </Button>
        <Button size="sm" onClick={onKeep}>
          Keep mine
        </Button>
      </div>
    </div>
  );
}

/**
 * Asks for a change to one line and shows the answer. Leaving the page, the
 * line changing or a new draft unmounts it, which drops an answer on its way.
 */
export function LineChange({
  id,
  line,
  model,
  onModel,
  ask,
  onEditorCount,
  onUse,
  onClose,
}: {
  id: string;
  line: StudioLine;
  model: ModelChoice;
  onModel: (choice: ModelChoice) => void;
  ask: AskForLine;
  onEditorCount: (change: 1 | -1) => void;
  onUse: (edit: LineEdit) => void;
  onClose: () => void;
}) {
  const [action, setAction] = useState<LineAction>("clearer");
  const [note, setNote] = useState("");
  const [isAsking, setIsAsking] = useState(false);
  const [message, setMessage] = useState("");
  const [proposal, setProposal] = useState<LineProposal | null>(null);
  // A ref, not state: a second click can come before the page redraws.
  const inFlight = useRef<AbortController | null>(null);
  useEffect(
    () => () => {
      inFlight.current?.abort();
      inFlight.current = null;
    },
    [],
  );
  useEffect(() => {
    onEditorCount(1);
    return () => onEditorCount(-1);
  }, [onEditorCount]);

  const send = async () => {
    if (inFlight.current) return;
    if (isMissingNote(action, note)) {
      setMessage("Say what you want in the note first. Nothing was sent.");
      return;
    }
    const controller = new AbortController();
    inFlight.current = controller;
    setIsAsking(true);
    setMessage("Asking for a change to this line…");
    try {
      const answer = await ask(line, { action, instruction: note }, controller.signal);
      if (controller.signal.aborted) return;
      if (!answersLine(answer, line)) {
        setMessage("This line has changed since you asked, so the answer was not used.");
      } else if (answer.proposed === null) {
        setMessage(`${answer.reason} ${wentTo(answer.sent_to)}`);
      } else {
        setMessage("");
        setProposal(answer);
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      setMessage(whyNot(error));
    }
    inFlight.current = null;
    setIsAsking(false);
  };

  const proposed = proposal?.proposed;
  return (
    <div
      id={id}
      role="group"
      aria-label="Change this line"
      className="mt-1 space-y-3 rounded-[var(--radius)] border border-rule bg-paper p-3"
    >
      {proposal && proposed ? (
        <Proposal
          proposal={proposal}
          proposed={proposed}
          onKeep={onClose}
          onUse={() =>
            onUse({
              line_id: proposal.line_id,
              original: proposal.original,
              tailored: proposed,
              answered_by: proposal.sent_to.at(-1) ?? null,
            })
          }
        />
      ) : (
        <>
          <fieldset disabled={isAsking}>
            <legend className="text-xs text-ink-soft">Make it</legend>
            <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1">
              {LINE_ACTIONS.map(({ value, label }) => (
                <label key={value} className="flex items-center gap-1.5 text-xs">
                  <input
                    type="radio"
                    className="accent-go"
                    name={`${id}-action`}
                    value={value}
                    checked={action === value}
                    onChange={() => setAction(value)}
                  />
                  {label}
                </label>
              ))}
            </div>
          </fieldset>
          <label className="grid gap-1 text-xs text-ink-soft">
            Note (optional)
            <textarea
              className="min-h-14 rounded-[var(--radius)] border border-rule bg-paper px-2 py-1 text-sm text-ink"
              maxLength={MAX_NOTE}
              readOnly={isAsking}
              value={note}
              onChange={(event) => setNote(event.target.value)}
            />
          </label>
          <WritingModel value={model} isLocked={isAsking} onChange={onModel} />
          <p id={`${id}-goes-to`} className="text-xs text-ink-soft">
            {goesTo(model)}
          </p>
          <div className="flex flex-wrap gap-2">
            {/* Not `disabled`: that would drop the keyboard's place. */}
            <Button
              size="sm"
              variant="accent"
              aria-disabled={isAsking}
              aria-describedby={`${id}-goes-to`}
              className="aria-disabled:opacity-50"
              onClick={() => void send()}
            >
              {isAsking ? "Asking…" : "Ask for a change"}
            </Button>
            <Button size="sm" onClick={onClose}>
              {isAsking ? "Cancel" : "Close"}
            </Button>
          </div>
        </>
      )}
      <p role="status" className="text-xs text-ink-soft">
        {message}
      </p>
    </div>
  );
}
