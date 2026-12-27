"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { BoardControls } from "@/components/interview-design/excalidraw-board";
import { AiReviewPanel } from "@/components/interview-review/ai-review-panel";
import {
  AUTOSAVE_INTERVAL_MS,
  EXCALIDRAW_LOCAL_ASSET_PATH,
  MAX_NOTES_CHARS,
  buildExportFilename,
  createDesignSession,
  createDesignWorkspaceController,
  extractInitialScene,
  fetchDesignPrompts,
  fetchDesignSession,
  isSceneWithinLimit,
  listDesignSessions,
  patchDesignSession,
  type DesignPrompt,
  type DesignSceneData,
  type DesignSessionOut,
  type DesignWorkspaceController,
  type DesignWorkspaceSnapshot,
} from "@/lib/interview-design";
import { designReviewBlocker } from "@/lib/interview-review";
import { deskDateTime } from "@/lib/text";

const ExcalidrawBoard = dynamic(
  async () => {
    if (typeof window !== "undefined") {
      window.EXCALIDRAW_ASSET_PATH = EXCALIDRAW_LOCAL_ASSET_PATH;
    }
    return import("@/components/interview-design/excalidraw-board");
  },
  {
    ssr: false,
    loading: () => (
      <div className="flex h-full items-center justify-center bg-paper text-sm text-ink-soft" role="status">
        Loading local whiteboard…
      </div>
    ),
  },
);

export function SystemDesignWorkspace() {
  const [prompts, setPrompts] = useState<DesignPrompt[]>([]);
  const [loadingMeta, setLoadingMeta] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [exportMessage, setExportMessage] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const [boardOpen, setBoardOpen] = useState(false);

  const controlsRef = useRef<BoardControls | null>(null);
  const [controller] = useState<DesignWorkspaceController>(() =>
    createDesignWorkspaceController({
      createSession: createDesignSession,
      patchSession: patchDesignSession,
      fetchSession: fetchDesignSession,
      getScene: (expectedBoardToken) => {
        const controls = controlsRef.current;
        if (!controls) return null;
        if (expectedBoardToken !== undefined && controls.boardToken !== expectedBoardToken) {
          return null;
        }
        return controls.getScene();
      },
    }),
  );
  const [snapshot, setSnapshot] = useState<DesignWorkspaceSnapshot>(() => controller.getSnapshot());

  useEffect(() => {
    const unsubscribe = controller.subscribe(setSnapshot);
    setSnapshot(controller.getSnapshot());
    return () => {
      unsubscribe();
      controller.cancelPending();
    };
  }, [controller]);

  useEffect(() => {
    const abortController = new AbortController();
    async function loadInitial() {
      setLoadingMeta(true);
      setLoadError(null);
      try {
        const [promptList, sessionList] = await Promise.all([
          fetchDesignPrompts(abortController.signal),
          listDesignSessions(abortController.signal),
        ]);
        if (abortController.signal.aborted) return;
        setPrompts(promptList);
        controller.setSessions(sessionList);
      } catch (err) {
        if (!abortController.signal.aborted) {
          setLoadError(err instanceof Error ? err.message : "Could not load system-design prompts and sessions.");
        }
      } finally {
        if (!abortController.signal.aborted) {
          setLoadingMeta(false);
        }
      }
    }
    void loadInitial();
    return () => abortController.abort();
  }, [controller]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      void controller.persistIfDirty(false);
    }, AUTOSAVE_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [controller]);

  const selectedPrompt = useMemo(
    () => prompts.find((item) => item.id === snapshot.selectedPromptId) ?? null,
    [prompts, snapshot.selectedPromptId],
  );

  const handleBoardHydrate = useCallback(
    (scene: DesignSceneData, boardToken: number) => {
      controller.hydrateScene(scene, boardToken);
    },
    [controller],
  );

  const handleSceneChange = useCallback(
    (scene: DesignSceneData, boardToken: number) => {
      setExportMessage(null);
      controller.updateScene(scene, boardToken);
    },
    [controller],
  );

  const handleControlsReady = useCallback((controls: BoardControls | null, boardToken: number) => {
    if (controls) {
      controlsRef.current = controls;
    } else if (controlsRef.current?.boardToken === boardToken) {
      controlsRef.current = null;
    }
  }, []);

  function handleNotesChange(nextNotes: string) {
    controller.updateNotes(nextNotes);
  }

  async function handlePromptChange(nextPromptId: string) {
    setExportMessage(null);
    await controller.changePrompt(nextPromptId);
  }

  async function handleNewBoard() {
    setExportMessage(null);
    setBoardOpen(true);
    await controller.startNewBoard();
  }

  async function handleSelectSession(sessionId: string) {
    if (!sessionId) return;
    setExportMessage(null);
    setBoardOpen(true);
    await controller.selectSession(sessionId);
  }

  async function handleExportPng() {
    if (!controlsRef.current || exporting) return;
    setExporting(true);
    setExportMessage(null);
    try {
      const blob = await controlsRef.current.exportPng();
      if (!blob) {
        setExportMessage("Draw at least one shape before exporting a PNG.");
        return;
      }
      const filename = buildExportFilename(selectedPrompt?.title, snapshot.activeSessionId);
      const url = URL.createObjectURL(blob);
      try {
        const link = document.createElement("a");
        link.href = url;
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
      } finally {
        URL.revokeObjectURL(url);
      }
      setExportMessage(`Exported ${filename} locally in your browser.`);
    } catch (err) {
      setExportMessage(err instanceof Error ? err.message : "Could not export PNG.");
    } finally {
      setExporting(false);
    }
  }

  function promptTitleForSession(session: DesignSessionOut): string {
    const match = prompts.find((item) => item.id === session.prompt_id);
    return match ? match.title : session.prompt_id ?? "Freeform board";
  }

  const statusText = (() => {
    if (snapshot.loadingSession) return "Loading session…";
    if (snapshot.saveState === "saving") return "Saving…";
    if (snapshot.saveState === "dirty") return "Unsaved changes (autosaves every 10 s)";
    if (snapshot.saveState === "saved" && snapshot.lastSavedAt) {
      return `Saved · ${deskDateTime(snapshot.lastSavedAt)}`;
    }
    if (snapshot.saveState === "saved") return "Saved";
    if (snapshot.saveState === "error") return "Save failed";
    return "Local board · autosaves every 10 s when changed";
  })();

  const reviewBlocker = designReviewBlocker(snapshot.selectedPromptId, isSceneWithinLimit(snapshot.scene));
  // Only the live elements go; image files never do (the API reduces them to text).
  const reviewRequest =
    reviewBlocker || !snapshot.selectedPromptId
      ? null
      : {
          prompt_id: snapshot.selectedPromptId,
          scene: { elements: extractInitialScene(snapshot.scene).elements },
          notes: snapshot.notes,
        };

  return (
    <div className="space-y-5">
      {loadError ? (
        <p role="alert" className="aside aside-stop py-1 text-sm text-stop">
          {loadError}
        </p>
      ) : null}

      <section className="desk-card space-y-4" aria-label="Whiteboard controls">
        <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-[1.2fr_1.2fr_auto]">
          <label className="flex flex-col gap-1 text-xs text-ink-soft">
            System-design prompt
            <select
              aria-label="System-design prompt"
              value={snapshot.selectedPromptId ?? ""}
              onChange={(e) => void handlePromptChange(e.target.value)}
              disabled={loadingMeta}
              className="rounded-lg border border-rule bg-paper px-2.5 py-1.5 text-sm text-ink focus:border-brand focus:outline-none"
            >
              <option value="">Freeform board (no prompt)</option>
              {prompts.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.title}
                </option>
              ))}
            </select>
          </label>

          <label className="flex flex-col gap-1 text-xs text-ink-soft">
            Saved sessions ({snapshot.sessions.length})
            <select
              aria-label="Saved sessions"
              value={snapshot.loadingSessionId ?? snapshot.activeSessionId ?? ""}
              onChange={(e) => void handleSelectSession(e.target.value)}
              disabled={loadingMeta || snapshot.sessions.length === 0}
              className="rounded-lg border border-rule bg-paper px-2.5 py-1.5 text-sm text-ink focus:border-brand focus:outline-none"
            >
              <option value="">
                {snapshot.sessions.length === 0 ? "No saved sessions yet" : "Select a saved session…"}
              </option>
              {snapshot.sessions.map((session) => (
                <option key={session.id} value={session.id}>
                  {promptTitleForSession(session)} · {deskDateTime(session.updated_at)}
                </option>
              ))}
            </select>
          </label>

          <div className="flex flex-wrap items-end gap-2">
            <Button type="button" variant="secondary" size="sm" onClick={() => void handleNewBoard()}>
              New board
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={snapshot.saveState === "saving" || snapshot.loadingSession}
              onClick={() => void controller.persistIfDirty(true)}
            >
              Save now
            </Button>
            <Button
              type="button"
              variant="default"
              size="sm"
              disabled={!boardOpen || exporting}
              onClick={() => void handleExportPng()}
            >
              {exporting ? "Exporting…" : "Export PNG"}
            </Button>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-rule pt-3 text-xs text-ink-soft">
          <div className="flex flex-wrap items-center gap-2">
            <span role="status" data-testid="design-save-status" className="font-mono text-ink">
              {statusText}
            </span>
            <Badge variant="default" data-testid="design-element-count">
              {snapshot.elementCount} {snapshot.elementCount === 1 ? "shape" : "shapes"}
            </Badge>
            {snapshot.activeSessionId ? (
              <span className="font-mono text-ink-faint" data-testid="design-session-id">
                #{snapshot.activeSessionId.slice(0, 8)}
              </span>
            ) : null}
          </div>
          {exportMessage ? (
            <span role="status" data-testid="design-export-status" className="text-go">
              {exportMessage}
            </span>
          ) : (
            <span>Local only · no sharing or cloud upload</span>
          )}
        </div>

        {snapshot.saveError ? (
          <p role="alert" className="aside aside-stop py-1 text-sm text-stop">
            {snapshot.saveError}
          </p>
        ) : null}
      </section>

      {selectedPrompt ? (
        <section className="desk-card space-y-2.5" aria-label="Selected prompt" data-testid="selected-prompt-card">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-base font-semibold text-ink">{selectedPrompt.title}</h2>
            <div className="flex flex-wrap gap-1.5">
              {selectedPrompt.focus.map((topic) => (
                <Badge key={topic} variant="default">
                  {topic}
                </Badge>
              ))}
            </div>
          </div>
          <p className="text-sm leading-relaxed text-ink-soft">{selectedPrompt.prompt}</p>
        </section>
      ) : null}

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_21rem]">
        <section
          aria-label="Diagram canvas"
          className="h-[620px] min-h-[520px] overflow-hidden rounded-xl border border-rule bg-paper"
        >
          {boardOpen ? (
            <ExcalidrawBoard
              key={snapshot.boardKey}
              boardToken={snapshot.boardToken}
              initialScene={snapshot.initialScene}
              onHydrate={handleBoardHydrate}
              onSceneChange={handleSceneChange}
              onControlsReady={handleControlsReady}
            />
          ) : (
            <div
              className="flex h-full flex-col items-center justify-center gap-3 bg-paper p-6 text-center"
              data-testid="whiteboard-placeholder"
            >
              <p className="text-sm font-medium text-ink">Whiteboard is ready when you are</p>
              <p className="max-w-md text-xs leading-relaxed text-ink-soft">
                Pick a prompt or take notes first, then open the local Excalidraw canvas to sketch.
              </p>
              <Button type="button" size="sm" onClick={() => setBoardOpen(true)}>
                Open whiteboard
              </Button>
            </div>
          )}
        </section>

        <aside className="desk-card flex flex-col gap-3" aria-labelledby="design-notes-heading">
          <div className="flex items-center justify-between gap-2">
            <h2 id="design-notes-heading" className="text-sm font-semibold text-ink">
              Notes
            </h2>
            <span className="font-mono text-xs text-ink-faint tabular-nums">
              {snapshot.notes.length.toLocaleString("en-US")} / {MAX_NOTES_CHARS.toLocaleString("en-US")}
            </span>
          </div>
          <textarea
            aria-label="Architecture notes"
            value={snapshot.notes}
            onChange={(e) => handleNotesChange(e.target.value)}
            maxLength={MAX_NOTES_CHARS}
            placeholder="Requirements, capacity estimates, API sketch, data model, scaling bottlenecks, tradeoffs…"
            className="min-h-[440px] flex-1 resize-y rounded-lg border border-rule bg-paper p-3 text-sm leading-relaxed text-ink placeholder:text-ink-faint focus:border-brand focus:outline-none"
          />
          <p className="text-xs leading-relaxed text-ink-faint">
            Saved locally as Excalidraw JSON and plain text. PNG exports are rendered in your
            browser and never uploaded.
          </p>
        </aside>
      </div>

      <AiReviewPanel
        kind="design"
        request={reviewRequest}
        blocker={reviewBlocker}
        contextKey={`${snapshot.selectedPromptId ?? ""}:${snapshot.boardKey}`}
      />
    </div>
  );
}
