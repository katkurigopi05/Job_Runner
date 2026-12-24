"use client";

import { useEffect, useId, useState } from "react";

import { KaggleTelemetry } from "@/components/kaggle-telemetry";

type KaggleState =
  | "unconfigured"
  | "unreachable"
  | "expired"
  | "kernel_missing"
  | "helper_missing"
  | "helper_outdated"
  | "model_not_ready"
  | "ready"
  | "select_kernel";

interface KaggleStatus {
  state: KaggleState;
  detail: string;
  kernel_id: string | null;
  kernels: string[];
  kernel_options?: { id: string; label: string; state: KaggleState; model: string | null }[];
  model: string | null;
  context_tokens: number | null;
  agent_slots?: number;
}

interface SetupStatus {
  running: boolean;
  detail: string;
  connection: KaggleStatus | null;
  error: string | null;
}

const JOBS = ["writing", "answers", "typed"] as const;
type Job = (typeof JOBS)[number];
type Verdict = "passed" | "failed" | "untested";

interface ModelChoices {
  chosen: string;
  default: string;
  models: { id: string; label: string; context_tokens: number; verdicts: Record<Job, Verdict> }[];
}

const HEADINGS: Record<KaggleState, string> = {
  unconfigured: "Connect Kaggle",
  unreachable: "Kaggle connection unavailable",
  expired: "Kaggle session expired",
  kernel_missing: "Kaggle notebook unavailable",
  helper_missing: "Load the Kaggle helper",
  helper_outdated: "Update the Kaggle helper",
  model_not_ready: "Load the chosen Kaggle model",
  ready: "Kaggle ready",
  select_kernel: "Choose a Kaggle notebook",
};

const BUTTON =
  "rounded-lg border border-rule px-2.5 py-1 text-xs text-ink-soft transition-colors hover:border-ink-soft hover:text-ink disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ink-soft";
const INPUT =
  "min-w-0 rounded-lg border border-rule bg-paper px-2 py-1.5 text-xs text-ink disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ink-soft";

async function readModels(signal?: AbortSignal): Promise<ModelChoices> {
  const response = await fetch("/api/chat/kaggle/models", { cache: "no-store", signal });
  if (!response.ok) throw new Error("Could not read the Kaggle models.");
  return response.json();
}

async function readStatus(response: Response): Promise<KaggleStatus> {
  const body = await response.json();
  if (!response.ok) {
    throw new Error(body.error?.message ?? "Could not check the Kaggle connection.");
  }
  return body as KaggleStatus;
}

/** A saved URL and an active model are separate parts of Kaggle readiness. */
export function KaggleConnection() {
  const id = useId();
  const [status, setStatus] = useState<KaggleStatus | null>(null);
  const [busy, setBusy] = useState(true);
  const [loading, setLoading] = useState(false);
  const [progress, setProgress] = useState("");
  const [error, setError] = useState("");
  const [expanded, setExpanded] = useState(false);
  // What the dashboard can load, the one Kaggle answers with, and the one picked here.
  const [models, setModels] = useState<ModelChoices | null>(null);
  const [selected, setSelected] = useState("");
  // The URL contains credentials. Keep it in memory only until it is saved.
  const [serverUrl, setServerUrl] = useState("");
  const [kernelId, setKernelId] = useState("");
  const pending = busy || loading;
  const label = (model: string | undefined) =>
    models?.models.find((option) => option.id === model)?.label ?? "the chosen model";

  const selectedModel = models?.models.find((option) => option.id === selected);
  const failedJobs = JOBS.filter((job) => selectedModel?.verdicts?.[job] === "failed");
  const passedJobs = JOBS.filter((job) => selectedModel?.verdicts?.[job] === "passed");
  const verdictLabel = failedJobs.length
    ? `Not used for: ${failedJobs.join(", ")}`
    : passedJobs.length
      ? `Passed: ${passedJobs.join(", ")}`
      : "Not tested yet";

  function showModels(choices: ModelChoices) {
    setModels(choices);
    setSelected(choices.chosen);
  }

  useEffect(() => {
    const controller = new AbortController();
    void readModels(controller.signal)
      .then((choices) => {
        if (!controller.signal.aborted) showModels(choices);
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void fetch("/api/chat/kaggle/setup", { cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error("Could not check Kaggle setup.");
        const setup: SetupStatus = await response.json();
        if (controller.signal.aborted) return null;
        if (setup.running) {
          setProgress(setup.detail);
          setLoading(true);
          return null;
        }
        return fetch("/api/chat/kaggle/status", { cache: "no-store", signal: controller.signal });
      })
      .then((response) => response ? readStatus(response) : null)
      .then((body) => {
        if (!controller.signal.aborted && body) setStatus(body);
      })
      .catch(() => {
        if (!controller.signal.aborted) setError("Could not check the Kaggle connection. Try again.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setBusy(false);
      });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!loading) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const response = await fetch("/api/chat/kaggle/setup", {
          cache: "no-store", signal: controller.signal,
        });
        if (!response.ok) throw new Error("Could not check Kaggle setup progress.");
        const body: SetupStatus = await response.json();
        if (controller.signal.aborted) return;
        setProgress(body.detail);
        if (body.running) {
          timer = setTimeout(() => void poll(), 2000);
        } else {
          setLoading(false);
          if (body.connection) setStatus(body.connection);
          setError(body.error ?? (body.connection ? "" : "Kaggle setup stopped. Check the connection and retry."));
          void readModels().then(showModels).catch(() => undefined);
        }
      } catch {
        if (!controller.signal.aborted) {
          setLoading(false);
          setError("Could not check setup progress. Check the connection before retrying.");
        }
      }
    }
    timer = setTimeout(() => void poll(), 1000);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [loading]);

  async function loadHelper() {
    setBusy(true);
    setError("");
    try {
      const response = await fetch("/api/chat/kaggle/setup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(selected ? { model: selected } : {}),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error?.message ?? "Could not start Kaggle setup.");
      setProgress(body.detail);
      setLoading(body.running);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not start Kaggle setup.");
    } finally {
      setBusy(false);
    }
  }

  async function check() {
    setBusy(true);
    setError("");
    try {
      const response = await fetch("/api/chat/kaggle/status", { cache: "no-store" });
      setStatus(await readStatus(response));
    } catch (failure) {
      setStatus(null);
      setError(failure instanceof Error ? failure.message : "Could not check the Kaggle connection.");
    } finally {
      setBusy(false);
    }
  }

  async function connect() {
    setBusy(true);
    setError("");
    try {
      const response = await fetch("/api/chat/kaggle/connect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ server_url: serverUrl.trim(), kernel_id: kernelId || null }),
      });
      const body = await readStatus(response);
      setStatus(body);
      if (body.state === "select_kernel") {
        setKernelId("");
      } else if (["ready", "helper_missing", "helper_outdated", "model_not_ready"].includes(body.state)) {
        setServerUrl("");
        setKernelId("");
        setExpanded(false);
      }
    } catch (failure) {
      setStatus(null);
      setError(failure instanceof Error ? failure.message : "Could not save the Kaggle connection.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label="Kaggle connection" className="space-y-2 border-b border-rule px-3 py-2">
      <div className="flex flex-wrap items-center gap-2">
        <div role="status" aria-live="polite" className="min-w-0 flex-1 text-xs">
          <p className="text-ink">
            {loading ? `Loading ${label(selected)} and its helper…` : busy ? "Checking Kaggle connection…" : status ? HEADINGS[status.state] : "Kaggle status unavailable"}
          </p>
          {loading ? <p className="mt-1 text-ink-soft">{progress} First-time loading can take several minutes.</p> : !busy && status ? <p className="mt-1 text-ink-soft">{status.detail}</p> : null}
          {!pending && status?.state === "ready" ? (
            <p aria-label="Current Kaggle notebook" className="mt-1 text-ink">
              {status.kernel_options?.find((option) => option.id === status.kernel_id)?.label ?? "Current notebook"}
            </p>
          ) : null}
        </div>
        {models ? (
          <select
            aria-label="Kaggle model"
            value={selected}
            disabled={pending}
            onChange={(event) => setSelected(event.target.value)}
            className={INPUT}
          >
            {models.models.map((option) => (
              <option key={option.id} value={option.id}>
                {option.id === models.default ? `${option.label} (default)` : option.label}
              </option>
            ))}
          </select>
        ) : null}
        <button
          type="button"
          onClick={() => void loadHelper()}
          disabled={pending || status?.state === "unconfigured"}
          className={BUTTON}
        >
          {loading ? "Loading model…" : "Load Kaggle model"}
        </button>
        <button type="button" onClick={() => void check()} disabled={pending} className={BUTTON}>
          Check connection
        </button>
        <button
          type="button"
          aria-expanded={expanded}
          aria-controls={`${id}-form`}
          onClick={() => setExpanded((value) => !value)}
          disabled={pending}
          className={BUTTON}
        >
          Reconnect
        </button>
      </div>
      {selectedModel ? <p className="text-xs text-ink-soft">{verdictLabel}</p> : null}
      <p className="text-xs text-ink-faint">
        Kaggle answers with {label(models?.chosen)}, the model last loaded here. Loading the other one
        stops this one first, since only one fits on the GPUs; Jobrunner never switches by itself.
        Restarting Kaggle requires reconnecting here and loading a model again.
      </p>
      {!pending && status?.state === "ready" && (
        <KaggleTelemetry
          key={`${status.kernel_id}:${status.model}`}
          model={status.model}
          slots={status.agent_slots ?? 0}
          contextTokens={status.context_tokens}
        />
      )}
      {error ? <p role="alert" className="text-xs text-stop">{error}</p> : null}
      {expanded ? (
        <form
          id={`${id}-form`}
          className="space-y-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (!pending && serverUrl.trim()) void connect();
          }}
        >
          <div className="flex flex-col gap-1">
            <label htmlFor={`${id}-url`} className="text-xs text-ink-soft">VSCode Compatible URL</label>
            <input
              id={`${id}-url`}
              type="password"
              maxLength={2048}
              autoComplete="off"
              spellCheck={false}
              value={serverUrl}
              disabled={pending}
              onChange={(event) => {
                setServerUrl(event.target.value);
                setKernelId("");
                if (status?.state === "select_kernel") setStatus(null);
              }}
              className={INPUT}
              required
            />
          </div>
          {status?.state === "select_kernel" ? (
            <div className="flex flex-col gap-1">
              <label htmlFor={`${id}-kernel`} className="text-xs text-ink-soft">Kaggle notebook</label>
              <select
                id={`${id}-kernel`}
                value={kernelId}
                disabled={pending}
                onChange={(event) => setKernelId(event.target.value)}
                className={INPUT}
                required
              >
                <option value="">Choose a notebook</option>
                {status.kernels.map((kernel, index) => (
                  <option key={kernel} value={kernel}>
                    {status.kernel_options?.find((option) => option.id === kernel)?.label ?? `Notebook ${index + 1}`}
                  </option>
                ))}
              </select>
            </div>
          ) : null}
          <button
            type="submit"
            disabled={pending || !serverUrl.trim() || (status?.state === "select_kernel" && !kernelId)}
            className={BUTTON}
          >
            Save and check
          </button>
        </form>
      ) : null}
    </section>
  );
}
