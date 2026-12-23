"use client";

import { indentWithTab } from "@codemirror/commands";
import { javascript } from "@codemirror/lang-javascript";
import { python } from "@codemirror/lang-python";
import { HighlightStyle, indentUnit, syntaxHighlighting } from "@codemirror/language";
import { Compartment, type Extension } from "@codemirror/state";
import { keymap } from "@codemirror/view";
import { tags } from "@lezer/highlight";
import { EditorView, basicSetup } from "codemirror";
import { useEffect, useRef } from "react";
import type { Language } from "@/lib/interview-coding";

const LANGUAGE_EXTENSIONS: Record<Language, Extension> = {
  python: [python(), indentUnit.of("    ")],
  javascript: [javascript(), indentUnit.of("  ")],
};

// Theme tokens, not fixed colours, so the editor follows the light and dark themes.
const theme = EditorView.theme({
  "&": { height: "28rem", fontSize: "13px", color: "var(--color-ink)", backgroundColor: "var(--color-paper)" },
  "&.cm-focused": { outline: "2px solid var(--color-brand)", outlineOffset: "-1px" },
  ".cm-scroller": { fontFamily: "var(--font-mono)", lineHeight: "1.6" },
  ".cm-content": { caretColor: "var(--color-ink)" },
  ".cm-cursor": { borderLeftColor: "var(--color-ink)" },
  ".cm-gutters": {
    color: "var(--color-ink-faint)",
    backgroundColor: "var(--color-paper)",
    borderRight: "1px solid var(--color-rule)",
  },
  ".cm-activeLine, .cm-activeLineGutter": { backgroundColor: "var(--color-rule-soft)" },
  "&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground": {
    backgroundColor: "color-mix(in srgb, var(--color-data) 35%, transparent)",
  },
  ".cm-panels, .cm-tooltip": {
    color: "var(--color-ink)",
    backgroundColor: "var(--color-paper-raised)",
    borderColor: "var(--color-rule)",
  },
});

const highlight = HighlightStyle.define([
  { tag: [tags.keyword, tags.operatorKeyword, tags.modifier], color: "var(--color-attn-text)" },
  { tag: [tags.string, tags.special(tags.string)], color: "var(--color-go)" },
  { tag: [tags.number, tags.bool, tags.null], color: "var(--color-data)" },
  { tag: tags.comment, color: "var(--color-ink-faint)", fontStyle: "italic" },
  { tag: tags.definition(tags.variableName), fontWeight: "600" },
]);

interface CodeEditorProps {
  value: string;
  language: Language;
  label: string;
  onChange: (value: string) => void;
}

/**
 * Give each document its own `key`: undo history belongs to the mounted
 * editor, so sharing one would let undo bring back another document's code.
 */
export function CodeEditor({ value, language, label, onChange }: CodeEditorProps) {
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView | null>(null);
  const languageSlot = useRef(new Compartment());
  const initial = useRef({ value, language, label });
  const latestOnChange = useRef(onChange);

  useEffect(() => { latestOnChange.current = onChange; }, [onChange]);

  useEffect(() => {
    if (!host.current) return;
    const editor = new EditorView({
      parent: host.current,
      doc: initial.current.value,
      extensions: [
        basicSetup,
        keymap.of([indentWithTab]),
        languageSlot.current.of(LANGUAGE_EXTENSIONS[initial.current.language]),
        theme,
        syntaxHighlighting(highlight),
        EditorView.contentAttributes.of({ "aria-label": initial.current.label }),
        EditorView.updateListener.of((update) => {
          if (update.docChanged) latestOnChange.current(update.state.doc.toString());
        }),
      ],
    });
    view.current = editor;
    return () => {
      view.current = null;
      editor.destroy();
    };
  }, []);

  useEffect(() => {
    view.current?.dispatch({
      effects: languageSlot.current.reconfigure(LANGUAGE_EXTENSIONS[language]),
    });
  }, [language]);

  useEffect(() => {
    const editor = view.current;
    if (!editor || editor.state.doc.toString() === value) return;
    editor.dispatch({ changes: { from: 0, to: editor.state.doc.length, insert: value } });
  }, [value]);

  return <div ref={host} className="overflow-hidden rounded-lg border border-rule" />;
}
