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
  exportPng: () => Promise<Blob | null>;
  getScene: () => DesignSceneData;
}

interface ExcalidrawBoardProps {
  initialScene: DesignSceneData;
  onHydrate: (scene: DesignSceneData) => void;
  onSceneChange: (scene: DesignSceneData) => void;
  onControlsReady: (controls: BoardControls | null) => void;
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
  initialScene,
  onHydrate,
  onSceneChange,
  onControlsReady,
}: ExcalidrawBoardProps) {
  const apiRef = useRef<ExcalidrawImperativeAPI | null>(null);
  const hydratedRef = useRef(false);
  const lastFingerprintRef = useRef<string | null>(null);
  const onHydrateRef = useRef(onHydrate);
  const onSceneChangeRef = useRef(onSceneChange);
  const onControlsReadyRef = useRef(onControlsReady);

  useEffect(() => {
    onHydrateRef.current = onHydrate;
    onSceneChangeRef.current = onSceneChange;
    onControlsReadyRef.current = onControlsReady;
  }, [onHydrate, onSceneChange, onControlsReady]);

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
    onControlsReadyRef.current({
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
      getScene: () =>
        sanitizeSceneForSave(
          api.getSceneElements() as unknown as readonly Record<string, unknown>[],
          api.getAppState() as unknown as Record<string, unknown>,
        ),
    });
  }, []);

  useEffect(() => {
    return () => {
      apiRef.current = null;
      onControlsReadyRef.current(null);
    };
  }, []);

  const handleChange = useCallback(
    (elements: readonly Record<string, unknown>[], appState: Record<string, unknown>) => {
      const sanitized = sanitizeSceneForSave(elements, appState);
      const fp = sceneFingerprint(sanitized);
      if (!hydratedRef.current) {
        hydratedRef.current = true;
        lastFingerprintRef.current = fp;
        onHydrateRef.current(sanitized);
        return;
      }
      if (fp === lastFingerprintRef.current) {
        return;
      }
      lastFingerprintRef.current = fp;
      onSceneChangeRef.current(sanitized);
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
