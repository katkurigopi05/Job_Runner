"use client";

import { Check, Pencil, Undo2, X } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type {
  LineEdit,
  StudioBullet,
  StudioLine,
  StudioPreview,
} from "@/lib/studio-api";
import {
  holdsBullets,
  lineIn,
  undoOf,
  withEdit,
  withoutEdit,
  type ModelChoice,
} from "@/lib/studio-line";
import { LineChange, type AskForLine } from "./line-change";

type Origin = StudioLine["origin"] | "edit";

const ORIGIN_LABEL: Record<Origin, string> = {
  resume: "your résumé",
  internship: "internship",
  certification: "certification",
  rewrite: "rewrite",
  edit: "your edit",
};

const ORIGIN_VARIANT: Record<Origin, "default" | "go" | "attn" | "wait"> = {
  resume: "default",
  internship: "go",
  certification: "go",
  rewrite: "wait",
  edit: "attn",
};

const STATUS_VARIANT: Record<
  StudioBullet["status"],
  "default" | "go" | "stop" | "wait"
> = {
  kept: "default",
  "not asked": "default",
  rewritten: "go",
  edited: "go",
  refused: "stop",
  "provider failed": "wait",
};

type DraftViewProps = {
  preview: StudioPreview;
  sections: Record<string, string[]>;
  ownerEdits: string[];
  onChange: (sections: Record<string, string[]>, ownerEdits: string[]) => void;
  /** Called with 1 when a line editor opens, and -1 when it closes or goes away. */
  onEditorCount: (change: 1 | -1) => void;
  lineEdits: LineEdit[];
  /** Puts a proposal the owner took in the draft, or takes one out again. */
  onTake: (sections: Record<string, string[]>, lineEdits: LineEdit[]) => void;
  askForLine: AskForLine;
  /** Who a line is sent to. The panel says so before it is. */
  lineModel: ModelChoice;
  onLineModel: (choice: ModelChoice) => void;
  /** Counts drafts, so an answer for the last one never shows on this one. */
  draftNumber: number;
};

type ChangeOptions = Pick<
  DraftViewProps,
  "askForLine" | "lineModel" | "onLineModel" | "draftNumber"
> & {
  line: StudioLine;
  /** Its wording has just been changed or put back. */
  hasFocus: boolean;
  onUse: (edit: LineEdit) => void;
  onUndo: (() => void) | null;
};

/** The button on one bullet, and the panel it opens. */
function ChangeLine({
  options,
  onEditorCount,
}: {
  options: ChangeOptions;
  onEditorCount: DraftViewProps["onEditorCount"];
}) {
  const [isOpen, setIsOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const { line, hasFocus, onUndo } = options;
  // Taking a proposal or undoing one replaces the line, and the focused button with it.
  useEffect(() => {
    if (hasFocus) button.current?.focus();
  }, [hasFocus]);
  return (
    <>
      <Button
        ref={button}
        size="sm"
        variant="ghost"
        className="-ml-2.5 mt-1"
        aria-label={`Change this line: ${line.text}`}
        aria-expanded={isOpen}
        aria-controls={isOpen ? panelId : undefined}
        onClick={() => setIsOpen((open) => !open)}
      >
        Change this line
      </Button>
      {onUndo ? (
        <Button
          size="sm"
          variant="ghost"
          className="mt-1"
          aria-label={`Undo the change to this line: ${line.text}`}
          onClick={onUndo}
        >
          Undo
        </Button>
      ) : null}
      {isOpen ? (
        <LineChange
          key={options.draftNumber}
          id={panelId}
          line={line}
          model={options.lineModel}
          onModel={options.onLineModel}
          ask={options.askForLine}
          onEditorCount={onEditorCount}
          onUse={options.onUse}
          onClose={() => {
            setIsOpen(false);
            button.current?.focus();
          }}
        />
      ) : null}
    </>
  );
}

function EditableLine({
  text,
  origin,
  original,
  change,
  isTyped,
  onEditorCount,
  onSave,
  onRemove,
  onRestore,
}: {
  text: string;
  origin: Origin;
  original: string | null;
  change: ChangeOptions | null;
  /** A bullet the owner typed: there is no résumé line to check a change against. */
  isTyped: boolean;
  onEditorCount: DraftViewProps["onEditorCount"];
  onSave: (text: string) => void;
  onRemove: () => void;
  onRestore: (() => void) | null;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const isOpen = draft !== null;
  useEffect(() => {
    if (!isOpen) return;
    onEditorCount(1);
    return () => onEditorCount(-1);
  }, [isOpen, onEditorCount]);
  if (draft !== null) {
    return (
      <li className="flex items-start gap-2 py-1.5">
        <label className="flex-1">
          <span className="sr-only">Edit line</span>
          <textarea
            className="min-h-16 w-full rounded-[var(--radius)] border border-attn/50 bg-paper px-2 py-1 text-sm"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          />
        </label>
        <Button
          size="icon"
          variant="accent"
          aria-label="Keep this edit"
          onClick={() => {
            onSave(draft.trim());
            setDraft(null);
          }}
        >
          <Check aria-hidden />
        </Button>
        <Button
          size="icon"
          variant="ghost"
          aria-label="Cancel"
          onClick={() => setDraft(null)}
        >
          <X aria-hidden />
        </Button>
      </li>
    );
  }
  return (
    <li className="group flex items-start gap-3 py-1.5">
      <div className="min-w-0 flex-1">
        <p className="text-sm text-ink">{text}</p>
        {original ? (
          <p className="mt-0.5 text-xs text-ink-faint line-through">
            {original}
          </p>
        ) : null}
        {change ? (
          <ChangeLine options={change} onEditorCount={onEditorCount} />
        ) : null}
        {isTyped ? (
          <p className="mt-0.5 text-xs text-ink-faint">
            You typed this line, so there is no résumé line to check a change
            against.
          </p>
        ) : null}
      </div>
      <Badge
        variant={ORIGIN_VARIANT[origin]}
        className="shrink-0 font-mono text-[10px]"
      >
        {ORIGIN_LABEL[origin]}
      </Badge>
      <Button
        size="icon"
        variant="ghost"
        aria-label={`Edit: ${text}`}
        onClick={() => setDraft(text)}
      >
        <Pencil aria-hidden />
      </Button>
      {onRestore ? (
        <Button
          size="icon"
          variant="ghost"
          aria-label={`Restore original: ${original}`}
          onClick={onRestore}
        >
          <Undo2 aria-hidden />
        </Button>
      ) : null}
      <Button
        size="icon"
        variant="ghost"
        aria-label={`Remove: ${text}`}
        onClick={onRemove}
      >
        <X aria-hidden />
      </Button>
    </li>
  );
}

export function DraftView({
  preview,
  sections,
  ownerEdits,
  onChange,
  onEditorCount,
  lineEdits,
  onTake,
  askForLine,
  lineModel,
  onLineModel,
  draftNumber,
}: DraftViewProps) {
  const [focused, setFocused] = useState<{ lineId: string; text: string } | null>(null);
  const edited = new Set(ownerEdits);

  const replaceLine = (section: string, index: number, text: string) => {
    const lines = sections[section] ?? [];
    const next = text
      ? lines.map((line, at) => (at === index ? text : line))
      : lines.filter((_, at) => at !== index);
    const nextEdits =
      text && !lineIn(preview.lines, lineEdits, section, text)
        ? [...ownerEdits.filter((e) => e !== lines[index]), text]
        : ownerEdits;
    onChange({ ...sections, [section]: next }, nextEdits);
  };

  /** Puts `text` where a line was, with the changes that go with it. */
  const swapLine = (
    section: string,
    index: number,
    lineId: string,
    text: string,
    edits: LineEdit[],
  ) => {
    const next = (sections[section] ?? []).map((line, at) => (at === index ? text : line));
    setFocused({ lineId, text });
    onTake({ ...sections, [section]: next }, edits);
  };

  return (
    <section aria-labelledby="draft-heading" className="space-y-6">
      <h2 id="draft-heading" className="font-display text-xl">
        The draft, line by line
      </h2>
      {Object.entries(sections).map(([section, lines]) => (
        <div key={section}>
          <h3 className="font-mono text-xs uppercase tracking-widest text-ink-soft">
            {section}
          </h3>
          <ul className="mt-1 divide-y divide-rule">
            {lines.map((text, index) => {
              const line = lineIn(preview.lines, lineEdits, section, text);
              const origin: Origin = edited.has(text)
                ? "edit"
                : (line?.origin ?? "edit");
              const undo = undoOf(lineEdits, section, text);
              // Keyed by its text, not its place: removing a line above must not
              // close the editor in this one. The count tells repeats apart.
              return (
                <EditableLine
                  key={`${text}-${lines.slice(0, index).filter((above) => above === text).length}`}
                  text={text}
                  origin={origin}
                  original={
                    origin === "rewrite" ? (line?.original ?? null) : null
                  }
                  onRestore={
                    origin === "rewrite" && line?.original
                      ? () => replaceLine(section, index, line.original ?? "")
                      : null
                  }
                  change={
                    origin !== "edit" && line?.line_id
                      ? {
                          line,
                          askForLine,
                          lineModel,
                          onLineModel,
                          draftNumber,
                          hasFocus:
                            focused?.lineId === line.line_id &&
                            focused.text === text,
                          onUse: (edit) =>
                            swapLine(
                              section,
                              index,
                              edit.line_id,
                              edit.tailored,
                              withEdit(lineEdits, edit, text),
                            ),
                          onUndo: undo
                            ? () =>
                                swapLine(
                                  section,
                                  index,
                                  undo.line_id,
                                  undo.before.text,
                                  withoutEdit(lineEdits, undo),
                                )
                            : null,
                        }
                      : null
                  }
                  isTyped={origin === "edit" && holdsBullets(section)}
                  onEditorCount={onEditorCount}
                  onSave={(next) => replaceLine(section, index, next)}
                  onRemove={() => replaceLine(section, index, "")}
                />
              );
            })}
          </ul>
        </div>
      ))}
    </section>
  );
}

export function BulletTrace({ bullets }: { bullets: StudioBullet[] }) {
  const shown = bullets.filter(
    (b) => b.status !== "not asked" || b.targets.length > 0,
  );
  if (shown.length === 0) {
    return (
      <p className="text-sm text-ink-soft">
        No bullet can truthfully gain a term this posting asks for, so nothing
        was sent to a model.
      </p>
    );
  }
  return (
    <ol className="space-y-4">
      {shown.map((bullet) => (
        <li
          key={bullet.ref + bullet.original}
          className="border-l-2 border-rule pl-3"
        >
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={STATUS_VARIANT[bullet.status]}>
              {bullet.status}
            </Badge>
            <span className="font-mono text-[11px] text-ink-faint">
              {bullet.ref}
            </span>
          </div>
          <p className="mt-1 text-sm text-ink">{bullet.tailored}</p>
          {bullet.tailored !== bullet.original ? (
            <p className="text-xs text-ink-faint line-through">
              {bullet.original}
            </p>
          ) : null}
          {bullet.targets.length > 0 ? (
            <ul className="mt-1 space-y-0.5 text-xs text-ink-soft">
              {bullet.targets.map((target) => (
                <li key={target.term}>
                  <span className="font-medium text-ink">{target.term}</span> —
                  backed by{" "}
                  {target.kind === "repository"
                    ? "a linked repository"
                    : `“${target.evidence}”`}
                  {target.kind === "practice" ? " in this bullet" : ""}
                </li>
              ))}
            </ul>
          ) : null}
          {bullet.reason ? (
            <p className="mt-1 text-xs text-stop">Refused: {bullet.reason}</p>
          ) : null}
        </li>
      ))}
    </ol>
  );
}
