"use client";

import "@excalidraw/excalidraw/index.css";

import { DefaultSidebar, Excalidraw, MainMenu, exportToBlob } from "@excalidraw/excalidraw";
import type { ExcalidrawInitialDataState, ExcalidrawImperativeAPI, UIOptions } from "@excalidraw/excalidraw/types";
import { useCallback, useEffect, useMemo, useRef } from "react";
import {
  EXCALIDRAW_LOCAL_ASSET_PATH,
  extractInitialScene,
  sanitizeSceneForSave,
  sceneFingerprint,
  type DesignSceneData,
} from "@/lib/interview-design";

declare global {
  interface Window {
    EXCALIDRAW_ASSET_PATH?: string | string[];
  }
}

if (typeof window !== "undefined") {
  window.EXCALIDRAW_ASSET_PATH = EXCALIDRAW_LOCAL_ASSET_PATH;
}

export interface BoardControls {
  boardToken: number;
  exportPng: () => Promise<Blob | null>;
  getScene: () => DesignSceneData | null;
}

interface ExcalidrawBoardProps {
  boardToken: number;
  initialScene: DesignSceneData;
  onHydrate: (scene: DesignSceneData, boardToken: number) => void;
  onSceneChange: (scene: DesignSceneData, boardToken: number) => void;
  onControlsReady: (controls: BoardControls | null, boardToken: number) => void;
}

const LOCAL_ONLY_UI_OPTIONS: UIOptions = {
  canvasActions: {
    changeViewBackgroundColor: true,
    clearCanvas: true,
    export: false,
    loadScene: false,
    saveAsImage: false,
    saveToActiveFile: false,
    toggleTheme: true,
  },
  tools: {
    image: false,
  },
};

export default function ExcalidrawBoard({
  boardToken,
  initialScene,
  onHydrate,
  onSceneChange,
  onControlsReady,
}: ExcalidrawBoardProps) {
  const apiRef = useRef<ExcalidrawImperativeAPI | null>(null);
  const unmountedRef = useRef(false);
  const hydratedRef = useRef(false);
  const lastFingerprintRef = useRef<string | null>(null);
  const boardTokenRef = useRef(boardToken);
  const expectedInitialCountRef = useRef(extractInitialScene(initialScene).elements.length);
  const onHydrateRef = useRef(onHydrate);
  const onSceneChangeRef = useRef(onSceneChange);
  const onControlsReadyRef = useRef(onControlsReady);

  useEffect(() => {
    boardTokenRef.current = boardToken;
    expectedInitialCountRef.current = extractInitialScene(initialScene).elements.length;
    onHydrateRef.current = onHydrate;
    onSceneChangeRef.current = onSceneChange;
    onControlsReadyRef.current = onControlsReady;
  }, [boardToken, initialScene, onHydrate, onSceneChange, onControlsReady]);

  const initialData = useMemo<ExcalidrawInitialDataState>(() => {
    const parsed = extractInitialScene(initialScene);
    return {
      elements: parsed.elements as unknown as ExcalidrawInitialDataState["elements"],
      appState: {
        ...(parsed.appState.viewBackgroundColor !== undefined
          ? { viewBackgroundColor: parsed.appState.viewBackgroundColor }
          : {}),
        ...(typeof parsed.appState.gridSize === "number"
          ? { gridSize: parsed.appState.gridSize }
          : {}),
        collaborators: new Map(),
      },
    };
  }, [initialScene]);

  const handleApi = useCallback((api: ExcalidrawImperativeAPI) => {
    apiRef.current = api;
    const token = boardTokenRef.current;
    onControlsReadyRef.current(
      {
        boardToken: token,
        exportPng: async () => {
          const elements = api.getSceneElements();
          if (elements.length === 0) {
            return null;
          }
          const appState = api.getAppState();
          return exportToBlob({
            elements,
            appState: {
              ...appState,
              exportBackground: true,
              exportWithDarkMode: appState.theme === "dark",
            },
            files: api.getFiles(),
            mimeType: "image/png",
          });
        },
        getScene: () => {
          const sanitized = sanitizeSceneForSave(
            api.getSceneElements() as unknown as readonly Record<string, unknown>[],
            api.getAppState() as unknown as Record<string, unknown>,
          );
          if (
            !hydratedRef.current &&
            expectedInitialCountRef.current > 0 &&
            (sanitized.elements?.length ?? 0) === 0
          ) {
            return null;
          }
          return sanitized;
        },
      },
      token,
    );
  }, []);

  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
      apiRef.current = null;
      onControlsReadyRef.current(null, boardTokenRef.current);
    };
  }, []);

  const handleChange = useCallback(
    (elements: readonly Record<string, unknown>[], appState: Record<string, unknown>) => {
      if (unmountedRef.current) {
        return;
      }
      const sanitized = sanitizeSceneForSave(elements, appState);
      if (!hydratedRef.current) {
        if (expectedInitialCountRef.current > 0 && (sanitized.elements?.length ?? 0) === 0) {
          return;
        }
        const fp = sceneFingerprint(sanitized);
        hydratedRef.current = true;
        lastFingerprintRef.current = fp;
        onHydrateRef.current(sanitized, boardTokenRef.current);
        return;
      }
      const fp = sceneFingerprint(sanitized);
      if (fp === lastFingerprintRef.current) {
        return;
      }
      lastFingerprintRef.current = fp;
      onSceneChangeRef.current(sanitized, boardTokenRef.current);
    },
    [],
  );

  const renderTopRightUI = useCallback(() => null, []);

  return (
    <div className="design-whiteboard-host h-full w-full" data-testid="excalidraw-host">
      <style>{`
        .design-whiteboard-host .default-sidebar-trigger,
        .design-whiteboard-host .help-icon {
          display: none !important;
        }
      `}</style>
      <Excalidraw
        excalidrawAPI={handleApi}
        initialData={initialData}
        onChange={(elements, appState) =>
          handleChange(
            elements as unknown as readonly Record<string, unknown>[],
            appState as unknown as Record<string, unknown>,
          )
        }
        isCollaborating={false}
        aiEnabled={false}
        validateEmbeddable={false}
        UIOptions={LOCAL_ONLY_UI_OPTIONS}
        renderTopRightUI={renderTopRightUI}
        onLinkOpen={(_element, event) => {
          event.preventDefault();
        }}
      >
        <MainMenu>
          <MainMenu.DefaultItems.ClearCanvas />
          <MainMenu.DefaultItems.ToggleTheme />
          <MainMenu.DefaultItems.ChangeCanvasBackground />
        </MainMenu>
        <DefaultSidebar.Trigger style={{ display: "none" }} aria-hidden="true" tabIndex={-1} />
        <DefaultSidebar>{null}</DefaultSidebar>
      </Excalidraw>
    </div>
  );
}
