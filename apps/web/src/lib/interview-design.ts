/**
 * Client types mirrored from `packages/interview/coding/contracts.py` and
 * fetchers / scene helpers for the local system-design whiteboard
 * (`/api/interview/design/*`).
 *
 * Privacy: scenes are stored as Excalidraw JSON text (<= 2 MiB) alongside
 * plain-text notes. Images are never uploaded; PNG export runs locally in the
 * browser.
 */

export const MAX_SCENE_BYTES = 2 * 1024 * 1024;
export const MAX_NOTES_CHARS = 20_000;
export const AUTOSAVE_INTERVAL_MS = 10_000;
export const EXCALIDRAW_LOCAL_ASSET_PATH = "/excalidraw-assets/";

export interface DesignPrompt {
  id: string;
  title: string;
  prompt: string;
  focus: string[];
}

export interface DesignSceneAppState {
  viewBackgroundColor?: string;
  gridSize?: number | null;
}

export interface DesignSceneData {
  elements?: readonly Record<string, unknown>[];
  appState?: DesignSceneAppState;
  [key: string]: unknown;
}

export interface DesignSessionIn {
  prompt_id: string | null;
  scene: DesignSceneData;
  notes: string;
}

export interface DesignSessionPatch {
  scene?: DesignSceneData;
  notes?: string;
}

export interface DesignSessionOut {
  id: string;
  prompt_id: string | null;
  scene: DesignSceneData;
  notes: string;
  created_at: string;
  updated_at: string;
}

export class InterviewDesignApiError extends Error {
  readonly status: number;
  readonly code: string | null;

  constructor(message: string, status: number, code: string | null = null) {
    super(message);
    this.name = "InterviewDesignApiError";
    this.status = status;
    this.code = code;
  }
}

const PREFIX = "/api/interview/design";

async function parseResponse<T>(res: Response): Promise<T> {
  if (res.status === 204) {
    return undefined as T;
  }
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const errObj =
      body && typeof body === "object" && "error" in body && body.error && typeof body.error === "object"
        ? (body.error as { code?: unknown; message?: unknown })
        : null;
    const code = typeof errObj?.code === "string" ? errObj.code : null;
    const message =
      typeof errObj?.message === "string" && errObj.message
        ? errObj.message
        : `Request failed (${res.status})`;
    throw new InterviewDesignApiError(message, res.status, code);
  }
  return body as T;
}

async function designFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${PREFIX}${path}`, {
    cache: "no-store",
    ...init,
  });
  return parseResponse<T>(res);
}

function unwrapList<T>(value: unknown, key: string): T[] {
  if (Array.isArray(value)) return value as T[];
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    if (Array.isArray(record[key])) return record[key] as T[];
    if (Array.isArray(record.items)) return record.items as T[];
  }
  return [];
}

export async function fetchDesignPrompts(signal?: AbortSignal): Promise<DesignPrompt[]> {
  const data = await designFetch<unknown>("/prompts", { signal });
  return unwrapList<DesignPrompt>(data, "prompts");
}

export async function listDesignSessions(signal?: AbortSignal): Promise<DesignSessionOut[]> {
  const data = await designFetch<unknown>("/sessions", { signal });
  return unwrapList<DesignSessionOut>(data, "sessions");
}

export function fetchDesignSession(sessionId: string, signal?: AbortSignal): Promise<DesignSessionOut> {
  return designFetch<DesignSessionOut>(`/sessions/${encodeURIComponent(sessionId)}`, { signal });
}

export function createDesignSession(payload: DesignSessionIn): Promise<DesignSessionOut> {
  return designFetch<DesignSessionOut>("/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function patchDesignSession(
  sessionId: string,
  payload: DesignSessionPatch,
): Promise<DesignSessionOut> {
  return designFetch<DesignSessionOut>(`/sessions/${encodeURIComponent(sessionId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

/**
 * Strip volatile Excalidraw UI state (cursor, selection, scroll, collaborators Map,
 * binary image files) so persisted scenes stay deterministic JSON text and only
 * genuine board edits trigger autosave.
 */
export function sanitizeSceneForSave(
  elements: readonly Record<string, unknown>[],
  appState?: Record<string, unknown> | null,
): DesignSceneData {
  const activeElements = elements.filter((el) => el && el.isDeleted !== true);
  const safeAppState: DesignSceneAppState = {};
  if (appState && typeof appState.viewBackgroundColor === "string") {
    safeAppState.viewBackgroundColor = appState.viewBackgroundColor;
  }
  if (appState && (typeof appState.gridSize === "number" || appState.gridSize === null)) {
    safeAppState.gridSize = appState.gridSize;
  }
  return {
    elements: activeElements,
    appState: safeAppState,
  };
}

export function extractInitialScene(scene: DesignSceneData | null | undefined): {
  elements: Record<string, unknown>[];
  appState: DesignSceneAppState;
} {
  const rawElements = Array.isArray(scene?.elements)
    ? scene.elements.filter(
        (el): el is Record<string, unknown> => Boolean(el) && typeof el === "object" && el.isDeleted !== true,
      )
    : [];
  const rawApp =
    scene?.appState && typeof scene.appState === "object"
      ? (scene.appState as Record<string, unknown>)
      : null;
  const appState: DesignSceneAppState = {};
  if (rawApp && typeof rawApp.viewBackgroundColor === "string") {
    appState.viewBackgroundColor = rawApp.viewBackgroundColor;
  }
  if (rawApp && (typeof rawApp.gridSize === "number" || rawApp.gridSize === null)) {
    appState.gridSize = rawApp.gridSize;
  }
  return { elements: rawElements, appState };
}

/**
 * Excalidraw per-element bookkeeping fields that may be re-stamped on restore
 * or reconciliation without any visible change to what the owner drew.
 * Stripped from fingerprints only; persisted scenes remain complete.
 */
const VOLATILE_ELEMENT_KEYS = new Set([
  "version",
  "versionNonce",
  "updated",
  "index",
  "seed",
  "isDeleted",
  "lastCommittedPoint",
  "status",
]);

function canonicalizeForFingerprint(
  value: unknown,
  seen: WeakSet<object>,
  stripVolatileKeys: boolean,
): unknown {
  if (value === null || typeof value !== "object") {
    return value;
  }
  if (seen.has(value)) {
    throw new TypeError("Converting circular structure to JSON");
  }
  seen.add(value);
  try {
    if (Array.isArray(value)) {
      return value.map((item) => canonicalizeForFingerprint(item, seen, false));
    }
    const record = value as Record<string, unknown>;
    const out: Record<string, unknown> = {};
    for (const key of Object.keys(record).sort()) {
      if (stripVolatileKeys && VOLATILE_ELEMENT_KEYS.has(key)) {
        continue;
      }
      const entry = record[key];
      if (entry === undefined) {
        continue;
      }
      // On a shape, "none" has three spellings that Excalidraw swaps on restore
      // (`boundElements: null` comes back as `[]`), so absent, null and an empty
      // list compare equal. Seen only in the production build, on CI first.
      if (stripVolatileKeys && (entry === null || (Array.isArray(entry) && entry.length === 0))) {
        continue;
      }
      out[key] = canonicalizeForFingerprint(entry, seen, false);
    }
    return out;
  } finally {
    seen.delete(value);
  }
}

function normalizeElementsForFingerprint(scene: DesignSceneData): Record<string, unknown>[] {
  const seen = new WeakSet<object>();
  return extractInitialScene(scene).elements.map(
    (el) => canonicalizeForFingerprint(el, seen, true) as Record<string, unknown>,
  );
}

export function sceneFingerprint(scene: DesignSceneData): string {
  const normalized = extractInitialScene(scene);
  return JSON.stringify({
    elements: normalizeElementsForFingerprint(scene),
    appState: normalized.appState,
  });
}

export function draftFingerprint(scene: DesignSceneData, notes: string): string {
  return JSON.stringify({ scene: sceneFingerprint(scene), notes });
}

export function sceneByteLength(scene: DesignSceneData): number {
  return new TextEncoder().encode(JSON.stringify(scene)).length;
}

export function isSceneWithinLimit(scene: DesignSceneData): boolean {
  return sceneByteLength(scene) <= MAX_SCENE_BYTES;
}

export function countSceneElements(scene: DesignSceneData | null | undefined): number {
  return extractInitialScene(scene).elements.length;
}

export function buildExportFilename(promptTitle: string | null | undefined, sessionId: string | null): string {
  const base = (promptTitle || "system-design")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 48);
  const suffix = sessionId ? `-${sessionId.slice(0, 8)}` : "";
  return `${base || "system-design"}${suffix}.png`;
}

export const EMPTY_DESIGN_SCENE: DesignSceneData = { elements: [], appState: {} };

export type DesignSaveState = "idle" | "dirty" | "saving" | "saved" | "error";

export interface DesignWorkspaceSnapshot {
  boardToken: number;
  boardKey: number;
  selectedPromptId: string | null;
  activeSessionId: string | null;
  initialScene: DesignSceneData;
  scene: DesignSceneData;
  notes: string;
  elementCount: number;
  saveState: DesignSaveState;
  saveError: string | null;
  lastSavedAt: string | null;
  loadingSession: boolean;
  loadingSessionId: string | null;
  sessions: DesignSessionOut[];
}

export interface DesignWorkspaceDeps {
  createSession: (payload: DesignSessionIn) => Promise<DesignSessionOut>;
  patchSession: (sessionId: string, payload: DesignSessionPatch) => Promise<DesignSessionOut>;
  fetchSession: (sessionId: string, signal?: AbortSignal) => Promise<DesignSessionOut>;
  getScene?: (boardToken?: number) => DesignSceneData | null;
}

export interface DesignWorkspaceController {
  getSnapshot: () => DesignWorkspaceSnapshot;
  subscribe: (listener: (snapshot: DesignWorkspaceSnapshot) => void) => () => void;
  setSessions: (sessions: DesignSessionOut[]) => void;
  hydrateScene: (scene: DesignSceneData, boardToken?: number) => void;
  updateScene: (scene: DesignSceneData, boardToken?: number) => void;
  updateNotes: (nextNotes: string) => void;
  persistIfDirty: (force?: boolean) => Promise<boolean>;
  startNewBoard: (nextPromptId?: string | null) => Promise<boolean>;
  changePrompt: (nextPromptId: string) => Promise<boolean>;
  selectSession: (sessionId: string) => Promise<boolean>;
  cancelPending: () => void;
}

interface SavedBaseline {
  sceneFp: string;
  notes: string;
}

interface InFlightSave {
  seq: number;
  token: number;
  fp: string;
  promise: Promise<boolean>;
}

function isRestoredFromInitialScene(restored: DesignSceneData, initial: DesignSceneData): boolean {
  const restoredNorm = extractInitialScene(restored);
  const initialNorm = extractInitialScene(initial);

  if (
    initialNorm.appState.viewBackgroundColor !== undefined &&
    restoredNorm.appState.viewBackgroundColor !== undefined &&
    restoredNorm.appState.viewBackgroundColor !== initialNorm.appState.viewBackgroundColor
  ) {
    return false;
  }
  if (
    typeof initialNorm.appState.gridSize === "number" &&
    typeof restoredNorm.appState.gridSize === "number" &&
    restoredNorm.appState.gridSize !== initialNorm.appState.gridSize
  ) {
    return false;
  }

  const restoredEls = normalizeElementsForFingerprint(restored);
  const initialEls = normalizeElementsForFingerprint(initial);
  if (restoredEls.length !== initialEls.length) {
    return false;
  }
  for (let i = 0; i < initialEls.length; i += 1) {
    const initEl = initialEls[i];
    const restEl = restoredEls[i];
    for (const [key, initVal] of Object.entries(initEl)) {
      if (!(key in restEl) || JSON.stringify(restEl[key]) !== JSON.stringify(initVal)) {
        return false;
      }
    }
  }
  return true;
}

export function createDesignWorkspaceController(deps: DesignWorkspaceDeps): DesignWorkspaceController {
  const listeners = new Set<(snapshot: DesignWorkspaceSnapshot) => void>();

  const state: DesignWorkspaceSnapshot = {
    boardToken: 1,
    boardKey: 0,
    selectedPromptId: null,
    activeSessionId: null,
    initialScene: EMPTY_DESIGN_SCENE,
    scene: EMPTY_DESIGN_SCENE,
    notes: "",
    elementCount: 0,
    saveState: "idle",
    saveError: null,
    lastSavedAt: null,
    loadingSession: false,
    loadingSessionId: null,
    sessions: [],
  };

  let baseline: SavedBaseline = {
    sceneFp: sceneFingerprint(EMPTY_DESIGN_SCENE),
    notes: "",
  };
  let hasHydratedOnBoard = false;
  let hasSavedOnBoard = false;
  let hasSceneEditedOnBoard = false;
  let inFlightSave: InFlightSave | null = null;
  let nextSaveSeq = 0;
  let switchSeq = 0;
  let loadAbort: AbortController | null = null;

  function getSnapshot(): DesignWorkspaceSnapshot {
    return { ...state };
  }

  function emit(): void {
    const snap = getSnapshot();
    for (const listener of listeners) {
      listener(snap);
    }
  }

  function subscribe(listener: (snapshot: DesignWorkspaceSnapshot) => void): () => void {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  }

  function cancelPendingLoad(shouldEmit = true): void {
    if (loadAbort) {
      loadAbort.abort();
      loadAbort = null;
    }
    if (state.loadingSession || state.loadingSessionId !== null) {
      state.loadingSession = false;
      state.loadingSessionId = null;
      if (shouldEmit) {
        emit();
      }
    }
  }

  function readCurrentScene(): DesignSceneData {
    const liveScene = deps.getScene ? deps.getScene(state.boardToken) : null;
    return liveScene ?? state.scene;
  }

  function isDraftDirty(scene: DesignSceneData, notes: string): boolean {
    return sceneFingerprint(scene) !== baseline.sceneFp || notes !== baseline.notes;
  }

  function syncDirtySaveState(): void {
    if (state.saveState === "saving") return;
    try {
      if (isDraftDirty(state.scene, state.notes)) {
        state.saveState = "dirty";
      } else if (state.saveState === "dirty") {
        state.saveState = state.activeSessionId ? "saved" : "idle";
      }
    } catch {
      state.saveState = "dirty";
    }
  }

  function setSessions(sessions: DesignSessionOut[]): void {
    const seen = new Set(state.sessions.map((item) => item.id));
    const merged = [...state.sessions, ...sessions.filter((item) => !seen.has(item.id))];
    state.sessions = merged;
    emit();
  }

  function hydrateScene(scene: DesignSceneData, boardToken?: number): void {
    if (boardToken !== undefined && boardToken !== state.boardToken) {
      return;
    }
    // Ignore a premature empty mount callback before Excalidraw finishes
    // restoring a non-empty initial scene.
    if (
      !hasHydratedOnBoard &&
      !hasSavedOnBoard &&
      !hasSceneEditedOnBoard &&
      countSceneElements(state.initialScene) > 0 &&
      countSceneElements(scene) === 0
    ) {
      return;
    }
    state.scene = scene;
    state.elementCount = countSceneElements(scene);
    // Align only the initial scene baseline when Excalidraw restores the
    // loaded/new board (default appState or re-stamped metadata); never
    // overwrite baseline.notes.
    try {
      if (
        !hasHydratedOnBoard &&
        !hasSavedOnBoard &&
        !hasSceneEditedOnBoard &&
        isRestoredFromInitialScene(scene, state.initialScene)
      ) {
        hasHydratedOnBoard = true;
        baseline = {
          ...baseline,
          sceneFp: sceneFingerprint(scene),
        };
      }
    } catch {
      // Leave baseline untouched if serialization fails; persistIfDirty handles it.
    }
    syncDirtySaveState();
    emit();
  }

  function updateScene(scene: DesignSceneData, boardToken?: number): void {
    if (boardToken !== undefined && boardToken !== state.boardToken) {
      return;
    }
    // After a session load or New board, the first onChange that only restores
    // the loaded scene sets the baseline instead of counting as an edit,
    // regardless of whether it arrived via hydrateScene or updateScene.
    if (!hasHydratedOnBoard && !hasSavedOnBoard && !hasSceneEditedOnBoard) {
      try {
        if (countSceneElements(state.initialScene) > 0 && countSceneElements(scene) === 0) {
          return;
        }
        if (isRestoredFromInitialScene(scene, state.initialScene)) {
          hydrateScene(scene, boardToken);
          return;
        }
      } catch {
        // Fall through to standard update handling.
      }
    }
    state.scene = scene;
    state.elementCount = countSceneElements(scene);
    hasHydratedOnBoard = true;
    hasSceneEditedOnBoard = true;
    syncDirtySaveState();
    emit();
  }

  function updateNotes(nextNotes: string): void {
    state.notes = nextNotes.slice(0, MAX_NOTES_CHARS);
    syncDirtySaveState();
    emit();
  }

  async function persistIfDirty(force = false): Promise<boolean> {
    const saveToken = state.boardToken;
    if (inFlightSave && inFlightSave.token === saveToken) {
      return false;
    }

    let scene: DesignSceneData;
    let currentNotes: string;
    let fp: string;

    try {
      scene = readCurrentScene();
      state.scene = scene;
      currentNotes = state.notes;
      const sceneFp = sceneFingerprint(scene);
      fp = draftFingerprint(scene, currentNotes);

      const dirty = sceneFp !== baseline.sceneFp || currentNotes !== baseline.notes;
      if (!force && !dirty) {
        return true;
      }

      if (!isSceneWithinLimit(scene)) {
        const sizeMiB = (sceneByteLength(scene) / (1024 * 1024)).toFixed(2);
        if (state.boardToken === saveToken) {
          state.saveState = "error";
          state.saveError = `Scene JSON is ${sizeMiB} MiB, above the 2.00 MiB local limit.`;
          emit();
        }
        return false;
      }
    } catch (err) {
      if (state.boardToken === saveToken) {
        state.saveState = "error";
        state.saveError = err instanceof Error ? err.message : "Could not save whiteboard session.";
        emit();
      }
      return false;
    }

    const existingId = state.activeSessionId;
    const promptIdAtStart = state.selectedPromptId;

    state.saveState = "saving";
    state.saveError = null;
    emit();

    const saveSeq = ++nextSaveSeq;
    const runSave = async (): Promise<boolean> => {
      try {
        const saved = existingId
          ? await deps.patchSession(existingId, { scene, notes: currentNotes })
          : await deps.createSession({
              prompt_id: promptIdAtStart,
              scene,
              notes: currentNotes,
            });

        // A late save response for a board we already left changes nothing on screen
        // and never rebinds the active session ID.
        if (state.boardToken !== saveToken) {
          return false;
        }

        const persistedScene = saved.scene ?? scene;
        const persistedNotes = typeof saved.notes === "string" ? saved.notes : currentNotes;
        const persistedSceneFp = sceneFingerprint(persistedScene);

        state.activeSessionId = saved.id;
        baseline = { sceneFp: persistedSceneFp, notes: persistedNotes };
        hasSavedOnBoard = true;
        state.lastSavedAt = saved.updated_at;
        state.sessions = [saved, ...state.sessions.filter((item) => item.id !== saved.id)];

        const latestDirty =
          sceneFingerprint(state.scene) !== baseline.sceneFp || state.notes !== baseline.notes;
        state.saveState = latestDirty ? "dirty" : "saved";
        state.saveError = null;
        emit();
        return true;
      } catch (err) {
        if (state.boardToken !== saveToken) {
          return false;
        }
        state.saveState = "error";
        state.saveError = err instanceof Error ? err.message : "Could not save whiteboard session.";
        emit();
        return false;
      } finally {
        if (inFlightSave && inFlightSave.seq === saveSeq) {
          inFlightSave = null;
        }
      }
    };

    const savePromise = runSave();
    inFlightSave = { seq: saveSeq, token: saveToken, fp, promise: savePromise };
    return savePromise;
  }

  type SwitchPrecheck = "ready" | "error" | "needs_save";

  function precheckBeforeSwitch(expectedToken: number): SwitchPrecheck {
    try {
      const scene = readCurrentScene();
      state.scene = scene;
      const currentNotes = state.notes;
      const currentFp = draftFingerprint(scene, currentNotes);
      const dirty = sceneFingerprint(scene) !== baseline.sceneFp || currentNotes !== baseline.notes;
      if (!dirty) {
        return "ready";
      }
      // If the exact current draft is already being saved in flight, switching can
      // proceed immediately while the late-save guard isolates the old board's response.
      if (inFlightSave && inFlightSave.token === expectedToken && inFlightSave.fp === currentFp) {
        return "ready";
      }
      return "needs_save";
    } catch (err) {
      if (state.boardToken === expectedToken) {
        state.saveState = "error";
        state.saveError = err instanceof Error ? err.message : "Could not save whiteboard session.";
        emit();
      }
      return "error";
    }
  }

  async function saveDirtyBeforeSwitch(expectedToken: number): Promise<boolean> {
    // If an older draft for this board is still in flight, let it finish before
    // saving the newer edits so we do not create duplicate sessions.
    if (inFlightSave && inFlightSave.token === expectedToken) {
      await inFlightSave.promise;
      if (state.boardToken !== expectedToken) {
        return false;
      }
    }
    const ok = await persistIfDirty(false);
    return ok && state.boardToken === expectedToken;
  }

  async function startNewBoard(nextPromptId?: string | null): Promise<boolean> {
    const mySwitchSeq = ++switchSeq;
    cancelPendingLoad();
    const startToken = state.boardToken;

    const precheck = precheckBeforeSwitch(startToken);
    if (precheck === "error") {
      return false;
    }
    if (precheck === "needs_save") {
      const ready = await saveDirtyBeforeSwitch(startToken);
      if (!ready || switchSeq !== mySwitchSeq || state.boardToken !== startToken) {
        return false;
      }
    }

    state.boardToken += 1;
    state.boardKey += 1;
    state.activeSessionId = null;
    if (nextPromptId !== undefined) {
      state.selectedPromptId = nextPromptId;
    }
    state.notes = "";
    state.scene = EMPTY_DESIGN_SCENE;
    state.initialScene = EMPTY_DESIGN_SCENE;
    state.elementCount = 0;
    baseline = {
      sceneFp: sceneFingerprint(EMPTY_DESIGN_SCENE),
      notes: "",
    };
    hasHydratedOnBoard = false;
    hasSavedOnBoard = false;
    hasSceneEditedOnBoard = false;
    state.saveState = "idle";
    state.saveError = null;
    state.lastSavedAt = null;
    state.loadingSession = false;
    state.loadingSessionId = null;
    emit();
    return true;
  }

  async function changePrompt(nextPromptId: string): Promise<boolean> {
    const normalized = nextPromptId || null;
    if (normalized === state.selectedPromptId) {
      return true;
    }

    // A saved session's prompt cannot be changed in place; changing the prompt
    // starts a new session (also if an initial POST for this board is in flight).
    if (state.activeSessionId !== null || (inFlightSave !== null && inFlightSave.token === state.boardToken)) {
      return startNewBoard(normalized);
    }

    state.selectedPromptId = normalized;
    emit();
    return true;
  }

  async function selectSession(sessionId: string): Promise<boolean> {
    if (!sessionId) {
      return false;
    }
    if (sessionId === state.activeSessionId && !state.loadingSession) {
      return true;
    }

    const mySwitchSeq = ++switchSeq;
    cancelPendingLoad();
    const startToken = state.boardToken;

    const precheck = precheckBeforeSwitch(startToken);
    if (precheck === "error") {
      return false;
    }
    if (precheck === "needs_save") {
      const ready = await saveDirtyBeforeSwitch(startToken);
      if (!ready || switchSeq !== mySwitchSeq || state.boardToken !== startToken) {
        return false;
      }
    }

    const controller = new AbortController();
    loadAbort = controller;
    state.loadingSession = true;
    state.loadingSessionId = sessionId;
    state.saveError = null;
    emit();

    try {
      const loaded = await deps.fetchSession(sessionId, controller.signal);
      if (controller.signal.aborted || switchSeq !== mySwitchSeq || state.boardToken !== startToken) {
        return false;
      }

      const loadedScene = loaded.scene ?? EMPTY_DESIGN_SCENE;
      const loadedNotes = typeof loaded.notes === "string" ? loaded.notes : "";
      const loadedSceneFp = sceneFingerprint(loadedScene);

      state.boardToken += 1;
      state.boardKey += 1;
      state.activeSessionId = loaded.id;
      state.selectedPromptId = loaded.prompt_id;
      state.notes = loadedNotes;
      state.scene = loadedScene;
      state.initialScene = loadedScene;
      state.elementCount = countSceneElements(loadedScene);
      baseline = { sceneFp: loadedSceneFp, notes: loadedNotes };
      hasHydratedOnBoard = false;
      hasSavedOnBoard = false;
      hasSceneEditedOnBoard = false;
      state.lastSavedAt = loaded.updated_at;
      state.saveState = "saved";
      state.saveError = null;
      state.loadingSession = false;
      state.loadingSessionId = null;
      if (loadAbort === controller) {
        loadAbort = null;
      }
      emit();
      return true;
    } catch (err) {
      if (controller.signal.aborted || switchSeq !== mySwitchSeq || state.boardToken !== startToken) {
        return false;
      }
      state.loadingSession = false;
      state.loadingSessionId = null;
      if (loadAbort === controller) {
        loadAbort = null;
      }
      state.saveError = err instanceof Error ? err.message : "Could not load saved session.";
      emit();
      return false;
    }
  }

  function cancelPending(): void {
    switchSeq += 1;
    cancelPendingLoad(false);
  }

  return {
    getSnapshot,
    subscribe,
    setSessions,
    hydrateScene,
    updateScene,
    updateNotes,
    persistIfDirty,
    startNewBoard,
    changePrompt,
    selectSession,
    cancelPending,
  };
}
