import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  EMPTY_DESIGN_SCENE,
  MAX_SCENE_BYTES,
  buildExportFilename,
  countSceneElements,
  createDesignWorkspaceController,
  draftFingerprint,
  extractInitialScene,
  isSceneWithinLimit,
  sanitizeSceneForSave,
  sceneByteLength,
  sceneFingerprint,
} from "../src/lib/interview-design.ts";

describe("sanitizeSceneForSave", () => {
  test("drops deleted elements and volatile UI state", () => {
    const scene = sanitizeSceneForSave(
      [
        { id: "a", type: "rectangle", isDeleted: false },
        { id: "b", type: "arrow", isDeleted: true },
      ],
      {
        viewBackgroundColor: "#ffffff",
        gridSize: 20,
        scrollX: 145,
        scrollY: -32,
        collaborators: new Map([["x", {}]]),
      },
    );

    assert.deepEqual(scene, {
      elements: [{ id: "a", type: "rectangle", isDeleted: false }],
      appState: { viewBackgroundColor: "#ffffff", gridSize: 20 },
    });
  });
});

describe("fingerprints and limits", () => {
  test("ignores transient appState fields and detects element or notes edits", () => {
    const a = sanitizeSceneForSave([{ id: "r1", version: 1 }], { viewBackgroundColor: "#fff", scrollX: 0 });
    const b = sanitizeSceneForSave([{ id: "r1", version: 1 }], { viewBackgroundColor: "#fff", scrollX: 500 });
    const c = sanitizeSceneForSave([{ id: "r1", version: 2 }], { viewBackgroundColor: "#fff", scrollX: 500 });

    assert.equal(sceneFingerprint(a), sceneFingerprint(b));
    assert.notEqual(sceneFingerprint(a), sceneFingerprint(c));
    assert.equal(draftFingerprint(a, "notes"), draftFingerprint(b, "notes"));
    assert.notEqual(draftFingerprint(a, "notes"), draftFingerprint(a, "notes updated"));
  });

  test("enforces the 2 MiB scene byte cap", () => {
    const small = { elements: [{ id: "1" }], appState: {} };
    assert.equal(isSceneWithinLimit(small), true);
    assert.ok(sceneByteLength(small) < MAX_SCENE_BYTES);

    const oversized = { elements: [{ id: "big", text: "x".repeat(MAX_SCENE_BYTES) }], appState: {} };
    assert.equal(isSceneWithinLimit(oversized), false);
  });

  test("extractInitialScene handles empty and invalid shapes safely", () => {
    assert.deepEqual(extractInitialScene({}), { elements: [], appState: {} });
    assert.equal(countSceneElements(undefined), 0);
    assert.equal(countSceneElements({ elements: [{ id: "1" }, { id: "2", isDeleted: true }] }), 1);
  });
});

describe("buildExportFilename", () => {
  test("sanitizes prompt titles and appends short session id", () => {
    assert.equal(
      buildExportFilename("URL Shortener / Global!", "00000000-0000-4000-8500-000000000001"),
      "url-shortener-global-00000000.png",
    );
    assert.equal(buildExportFilename(null, null), "system-design.png");
  });
});

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function makeSession(id, overrides = {}) {
  return {
    id,
    prompt_id: null,
    scene: EMPTY_DESIGN_SCENE,
    notes: "",
    created_at: "2026-01-15T12:00:00Z",
    updated_at: "2026-01-15T12:00:00Z",
    ...overrides,
  };
}

describe("createDesignWorkspaceController", () => {
  test("BLOCK 1: late save completion for an older board changes nothing and never rebinds activeSessionId", async () => {
    const firstPost = deferred();
    const secondPost = deferred();
    const createCalls = [];
    const patchCalls = [];

    const controller = createDesignWorkspaceController({
      createSession: async (payload) => {
        createCalls.push(payload);
        return createCalls.length === 1 ? firstPost.promise : secondPost.promise;
      },
      patchSession: async (id, payload) => {
        patchCalls.push({ id, payload });
        return makeSession(id, { scene: payload.scene, notes: payload.notes ?? "" });
      },
      fetchSession: async () => {
        throw new Error("unexpected fetch");
      },
    });

    controller.updateNotes("Board A draft");
    const saveA = controller.persistIfDirty(true);
    assert.equal(controller.getSnapshot().saveState, "saving");

    // Switch to a new board while Board A's POST is still in flight.
    const switched = await controller.startNewBoard();
    assert.equal(switched, true);
    const snapBeforeLate = controller.getSnapshot();
    assert.equal(snapBeforeLate.activeSessionId, null);
    assert.equal(snapBeforeLate.saveState, "idle");
    assert.equal(snapBeforeLate.notes, "");

    // Late POST response for Board A arrives after switching to Board B.
    firstPost.resolve(
      makeSession("session-a", {
        notes: "Board A draft",
        updated_at: "2026-01-15T12:05:00Z",
      }),
    );
    assert.equal(await saveA, false);

    // Board B on screen must be completely unchanged and never rebound to session-a.
    const snapAfterLate = controller.getSnapshot();
    assert.equal(snapAfterLate.activeSessionId, null);
    assert.equal(snapAfterLate.saveState, "idle");
    assert.equal(snapAfterLate.lastSavedAt, null);
    assert.deepEqual(snapAfterLate.sessions, []);

    // Saving Board B creates a brand-new session instead of PATCHing session-a.
    controller.updateNotes("Board B draft");
    const saveB = controller.persistIfDirty(true);
    secondPost.resolve(makeSession("session-b", { notes: "Board B draft" }));
    assert.equal(await saveB, true);
    assert.equal(createCalls.length, 2);
    assert.equal(patchCalls.length, 0);
    assert.equal(controller.getSnapshot().activeSessionId, "session-b");
  });

  test("BLOCK 1: late save failure for an older board does not clobber the active board", async () => {
    const firstPost = deferred();
    const controller = createDesignWorkspaceController({
      createSession: () => firstPost.promise,
      patchSession: async () => {
        throw new Error("unexpected patch");
      },
      fetchSession: async () => {
        throw new Error("unexpected fetch");
      },
    });

    controller.updateNotes("Board A draft");
    const saveA = controller.persistIfDirty(true);
    assert.equal(await controller.startNewBoard(), true);

    firstPost.reject(new Error("network timeout"));
    assert.equal(await saveA, false);
    assert.equal(controller.getSnapshot().saveState, "idle");
    assert.equal(controller.getSnapshot().saveError, null);
  });

  test("BLOCK 2a: stale session load finishing after New board or another selection is ignored", async () => {
    const load1 = deferred();
    const load2 = deferred();
    const abortedSignals = [];

    const controller = createDesignWorkspaceController({
      createSession: async (p) => makeSession("created", p),
      patchSession: async (id, p) => makeSession(id, p),
      fetchSession: async (id, signal) => {
        signal?.addEventListener("abort", () => abortedSignals.push(id));
        return id === "s1" ? load1.promise : load2.promise;
      },
    });

    // Start loading s1, then click New board before GET returns.
    const pendingS1 = controller.selectSession("s1");
    assert.equal(controller.getSnapshot().loadingSession, true);

    assert.equal(await controller.startNewBoard(), true);
    assert.equal(controller.getSnapshot().loadingSession, false);
    assert.deepEqual(abortedSignals, ["s1"]);

    // Even if s1 resolves anyway, the new draft must stay clean.
    load1.resolve(makeSession("s1", { notes: "Old S1 notes", scene: { elements: [{ id: "e1" }], appState: {} } }));
    assert.equal(await pendingS1, false);
    assert.equal(controller.getSnapshot().activeSessionId, null);
    assert.equal(controller.getSnapshot().notes, "");
    assert.equal(controller.getSnapshot().elementCount, 0);

    // Start loading s1 again (slow), then switch to s2 (fast).
    const slowS1 = deferred();
    const controller2 = createDesignWorkspaceController({
      createSession: async (p) => makeSession("created", p),
      patchSession: async (id, p) => makeSession(id, p),
      fetchSession: async (id) => (id === "s1" ? slowS1.promise : load2.promise),
    });

    const p1 = controller2.selectSession("s1");
    const p2 = controller2.selectSession("s2");
    load2.resolve(makeSession("s2", { notes: "Session 2 notes" }));
    assert.equal(await p2, true);
    assert.equal(controller2.getSnapshot().activeSessionId, "s2");

    slowS1.resolve(makeSession("s1", { notes: "Session 1 notes" }));
    assert.equal(await p1, false);
    assert.equal(controller2.getSnapshot().activeSessionId, "s2");
    assert.equal(controller2.getSnapshot().notes, "Session 2 notes");
  });

  test("BLOCK 2b: dirty edits are saved before replacing a board, and kept open if save fails", async () => {
    const created = [];
    let shouldFailSave = false;

    const controller = createDesignWorkspaceController({
      createSession: async (payload) => {
        if (shouldFailSave) throw new Error("backend unavailable");
        const sess = makeSession(`saved-${created.length + 1}`, payload);
        created.push(sess);
        return sess;
      },
      patchSession: async (id, payload) => {
        if (shouldFailSave) throw new Error("backend unavailable");
        return makeSession(id, payload);
      },
      fetchSession: async (id) => makeSession(id, { notes: `loaded-${id}` }),
    });

    // Unsaved edits saved before New board clears the canvas.
    controller.updateNotes("Important unsaved draft");
    assert.equal(await controller.startNewBoard(), true);
    assert.equal(created.length, 1);
    assert.equal(created[0].notes, "Important unsaved draft");
    assert.equal(controller.getSnapshot().notes, "");
    assert.equal(controller.getSnapshot().activeSessionId, null);

    // Unsaved edits saved before selecting another session.
    controller.updateNotes("Draft before switch");
    assert.equal(await controller.selectSession("existing-9"), true);
    assert.equal(created.length, 2);
    assert.equal(created[1].notes, "Draft before switch");
    assert.equal(controller.getSnapshot().activeSessionId, "existing-9");
    assert.equal(controller.getSnapshot().notes, "loaded-existing-9");

    // If saving fails, do not drop edits silently.
    shouldFailSave = true;
    controller.updateNotes("Must not be lost");
    assert.equal(await controller.startNewBoard(), false);
    assert.equal(controller.getSnapshot().notes, "Must not be lost");
    assert.equal(controller.getSnapshot().activeSessionId, "existing-9");
    assert.equal(controller.getSnapshot().saveState, "error");
    assert.match(controller.getSnapshot().saveError ?? "", /backend unavailable/);
  });

  test("FIX 3: changing prompt on a saved session saves pending edits and starts a new session", async () => {
    const creates = [];
    const patches = [];

    const controller = createDesignWorkspaceController({
      createSession: async (payload) => {
        const sess = makeSession(`sess-${creates.length + 1}`, payload);
        creates.push(sess);
        return sess;
      },
      patchSession: async (id, payload) => {
        patches.push({ id, payload });
        return makeSession(id, { prompt_id: "url-shortener", ...payload });
      },
      fetchSession: async () => {
        throw new Error("unexpected fetch");
      },
    });

    // Unsaved draft: prompt can change in place without losing notes.
    await controller.changePrompt("url-shortener");
    controller.updateNotes("URL shortener sketch");
    assert.equal(controller.getSnapshot().selectedPromptId, "url-shortener");
    assert.equal(controller.getSnapshot().notes, "URL shortener sketch");

    // Save the session (POST).
    assert.equal(await controller.persistIfDirty(true), true);
    assert.equal(creates.length, 1);
    assert.equal(creates[0].prompt_id, "url-shortener");
    assert.equal(controller.getSnapshot().activeSessionId, "sess-1");

    // Make an unsaved edit on sess-1, then pick a different prompt -> saves sess-1 and starts fresh.
    controller.updateNotes("URL shortener sketch + cache tier");
    assert.equal(await controller.changePrompt("rate-limiter"), true);
    assert.equal(patches.length, 1);
    assert.equal(patches[0].id, "sess-1");
    assert.equal(patches[0].payload.notes, "URL shortener sketch + cache tier");

    const snap = controller.getSnapshot();
    assert.equal(snap.activeSessionId, null);
    assert.equal(snap.selectedPromptId, "rate-limiter");
    assert.equal(snap.notes, "");
    assert.equal(snap.elementCount, 0);
    assert.equal(snap.saveState, "idle");

    // Next save creates a new session with the new prompt rather than PATCHing sess-1.
    controller.updateNotes("Token bucket notes");
    assert.equal(await controller.persistIfDirty(false), true);
    assert.equal(creates.length, 2);
    assert.equal(creates[1].prompt_id, "rate-limiter");
    assert.equal(controller.getSnapshot().activeSessionId, "sess-2");
  });

  test("FIX 4: autosaves on scene or notes changes and never marks early notes saved on hydrate", async () => {
    const creates = [];
    const patches = [];

    const controller = createDesignWorkspaceController({
      createSession: async (payload) => {
        const sess = makeSession(`sess-${creates.length + 1}`, payload);
        creates.push(sess);
        return sess;
      },
      patchSession: async (id, payload) => {
        patches.push({ id, payload });
        return makeSession(id, payload);
      },
      fetchSession: async () => {
        throw new Error("unexpected fetch");
      },
    });

    // Untouched board after hydrate does NOT autosave.
    const hydratedEmpty = { elements: [], appState: { viewBackgroundColor: "#ffffff", gridSize: 20 } };
    controller.hydrateScene(hydratedEmpty);
    assert.equal(await controller.persistIfDirty(false), true);
    assert.equal(creates.length, 0);

    // Early notes typed BEFORE hydrate must stay dirty and autosave.
    assert.equal(await controller.startNewBoard(), true);
    controller.updateNotes("Typed before Excalidraw mounted");
    assert.equal(controller.getSnapshot().saveState, "dirty");
    controller.hydrateScene(hydratedEmpty);
    assert.equal(controller.getSnapshot().saveState, "dirty");
    assert.equal(await controller.persistIfDirty(false), true);
    assert.equal(creates.length, 1);
    assert.equal(creates[0].notes, "Typed before Excalidraw mounted");

    // Scene-only change triggers autosave PATCH.
    controller.updateScene({ elements: [{ id: "r1", type: "rectangle" }], appState: { viewBackgroundColor: "#ffffff" } });
    assert.equal(await controller.persistIfDirty(false), true);
    assert.equal(patches.length, 1);

    // Notes-only change triggers autosave PATCH.
    controller.updateNotes("Typed before Excalidraw mounted + more");
    assert.equal(await controller.persistIfDirty(false), true);
    assert.equal(patches.length, 2);

    // No-op autosave after clean state does not write again.
    assert.equal(await controller.persistIfDirty(false), true);
    assert.equal(patches.length, 2);
  });

  test("FIX 5: scene retrieval and serialization errors stay inside try/catch with no unhandled rejection", async () => {
    let mode = "throw";
    const controller = createDesignWorkspaceController({
      createSession: async (p) => makeSession("s1", p),
      patchSession: async (id, p) => makeSession(id, p),
      fetchSession: async () => makeSession("s1"),
      getScene: () => {
        if (mode === "throw") {
          throw new Error("Excalidraw API unavailable");
        }
        const circular = { id: "c1" };
        circular.self = circular;
        return { elements: [circular], appState: {} };
      },
    });

    const res1 = await controller.persistIfDirty(true);
    assert.equal(res1, false);
    assert.equal(controller.getSnapshot().saveState, "error");
    assert.match(controller.getSnapshot().saveError ?? "", /Excalidraw API unavailable/);

    mode = "circular";
    const res2 = await controller.persistIfDirty(false);
    assert.equal(res2, false);
    assert.equal(controller.getSnapshot().saveState, "error");
    assert.ok(controller.getSnapshot().saveError);
  });
});
