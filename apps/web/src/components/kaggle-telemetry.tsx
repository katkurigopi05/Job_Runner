"use client";

import { useEffect, useState } from "react";
import { request } from "@/lib/api";
import { formatMemory, formatReading, formatUptime } from "@/lib/telemetry-format";

interface QueueMetrics {
  active_requests: number;
  active_chat: number;
  active_resume: number;
  active_agent: number;
  queued_requests: number;
  oldest_queue_ms: number | null;
  reserved_context_tokens: number;
}

interface GpuMetrics {
  index: number;
  utilization_pct: number | null;
  used_mib: number | null;
  total_mib: number | null;
  temperature_c: number | null;
}

interface HostMetrics {
  cpu_pct: number | null;
  ram_used_mib: number | null;
  ram_total_mib: number | null;
  uptime_s: number | null;
}

interface CallTiming {
  at: string;
  provider: string;
  model: string | null;
  prompt_tokens: number | null;
  answer_tokens: number | null;
  first_token_ms: number | null;
  answer_tokens_per_second: number | null;
}

interface Snapshot {
  model: string;
  shared_context: boolean;
  sampled_at: string;
  queue: QueueMetrics | null;
  gpus: GpuMetrics[];
  host?: HostMetrics | null;
}

interface SamplingState {
  model: string | null;
  lastGood?: { snapshot: Snapshot; receivedAt: number };
  failures: number;
}

const REFRESH_MS = 5000;
const FETCH_TIMEOUT_MS = 7000;
const UNAVAILABLE_AFTER = 3;
const number = new Intl.NumberFormat();
const gib = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });

function UsageBar({ label, value, max }: { label: string; value: number; max: number }) {
  return (
    <progress
      aria-label={label}
      value={Math.min(value, max)}
      max={max}
      className="h-1.5 w-full accent-ink"
    />
  );
}

function HostRow({ host }: { host: HostMetrics }) {
  return (
    <div role="group" aria-labelledby="kaggle-host-title" className="rounded-md border border-rule px-2 py-1.5">
      <h4 id="kaggle-host-title" className="font-medium text-ink">Kaggle host</h4>
      <dl className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-ink-soft">
        <div className="flex gap-1"><dt>CPU</dt><dd>{formatReading(host.cpu_pct, "%")}</dd></div>
        <div className="flex gap-1"><dt>RAM</dt><dd>{formatMemory(host.ram_used_mib)} / {formatMemory(host.ram_total_mib)}</dd></div>
        <div className="flex gap-1"><dt>Uptime</dt><dd>{formatUptime(host.uptime_s)}</dd></div>
      </dl>
    </div>
  );
}

function TimingsTable({ calls }: { calls: CallTiming[] | null | undefined }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-left tabular-nums">
        <caption className="pb-1 text-left font-medium text-ink">Last 20 calls</caption>
        <thead className="text-ink-soft">
          <tr>
            {["Provider", "Model", "Tokens in", "Tokens out", "First token", "Tokens/s"].map((heading) => (
              <th key={heading} scope="col" className="whitespace-nowrap px-2 py-1 font-medium">{heading}</th>
            ))}
          </tr>
        </thead>
        <tbody className="text-ink">
          {calls?.length ? calls.map((call, index) => (
            <tr key={`${call.at}-${index}`} className="border-t border-rule align-top">
              <td className="px-2 py-1">{call.provider}</td>
              <td className="px-2 py-1 [overflow-wrap:anywhere]">{call.model ?? "—"}</td>
              <td className="px-2 py-1">{formatReading(call.prompt_tokens)}</td>
              <td className="px-2 py-1">{formatReading(call.answer_tokens)}</td>
              <td className="whitespace-nowrap px-2 py-1">{formatReading(call.first_token_ms, " ms")}</td>
              <td className="px-2 py-1">{formatReading(call.answer_tokens_per_second)}</td>
            </tr>
          )) : (
            <tr className="border-t border-rule">
              <td colSpan={6} className="px-2 py-1 text-ink-soft">
                {calls === undefined ? "Loading timings…" : calls === null ? "Call timings unavailable" : "No calls recorded"}
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}

export function KaggleTelemetry({
  model, slots, contextTokens,
}: {
  model: string | null;
  slots: number;
  contextTokens: number | null;
}) {
  const [state, setState] = useState<SamplingState>();
  const [calls, setCalls] = useState<CallTiming[] | null>();
  const [now, setNow] = useState(Date.now);

  useEffect(() => {
    let active: AbortController | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function sampleSnapshot(controller: AbortController) {
      let lastGood: SamplingState["lastGood"];
      try {
        const response = await fetch("/api/chat/kaggle/metrics", {
          cache: "no-store",
          signal: controller.signal,
        });
        const snapshot: Snapshot | null = response.ok ? await response.json() : null;
        if (snapshot && snapshot.model === model && !controller.signal.aborted) {
          lastGood = { snapshot, receivedAt: Date.now() };
        }
      } catch {
        // Transport errors and timeouts both count as missed samples.
      }
      if (active !== controller) return;
      setState((previous) => {
        const current = previous?.model === model ? previous : undefined;
        return {
          model,
          lastGood: lastGood ?? current?.lastGood,
          failures: lastGood ? 0 : (current?.failures ?? 0) + 1,
        };
      });
    }

    async function sampleTimings(controller: AbortController) {
      try {
        const latest = await request<CallTiming[]>("/llm/timings?limit=20", { signal: controller.signal });
        if (active === controller && !controller.signal.aborted) setCalls(latest);
      } catch {
        if (active === controller) setCalls((previous) => previous ?? null);
      }
    }

    async function sample() {
      if (document.visibilityState !== "visible") return;
      const controller = new AbortController();
      active = controller;
      const deadline = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
      try {
        await Promise.all([sampleSnapshot(controller), sampleTimings(controller)]);
      } finally {
        clearTimeout(deadline);
      }
      if (active !== controller) return;
      active = undefined;
      timer = setTimeout(() => void sample(), REFRESH_MS);
    }

    function stopSampling() {
      clearTimeout(timer);
      active?.abort();
      active = undefined;
    }

    function visibilityChanged() {
      stopSampling();
      setNow(Date.now());
      void sample();
    }

    timer = setTimeout(() => void sample(), 0);
    const ageTimer = setInterval(() => setNow(Date.now()), 1000);
    document.addEventListener("visibilitychange", visibilityChanged);
    return () => {
      stopSampling();
      clearInterval(ageTimer);
      document.removeEventListener("visibilitychange", visibilityChanged);
    };
  }, [model]);

  const current = state?.model === model ? state : undefined;
  const lastGood = current?.lastGood;
  const snapshot = lastGood?.snapshot;
  const queue = snapshot?.queue;
  const unavailable = (current?.failures ?? 0) >= UNAVAILABLE_AFTER;
  const limit = contextTokens ? number.format(contextTokens) : null;
  return (
    <section aria-label="Kaggle live metrics" className="space-y-2 rounded-lg border border-rule p-2.5 text-xs">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3">
        <h3 className="font-medium text-ink">Live GPU &amp; inference</h3>
        <p className="text-ink-soft">
          {unavailable && "Live sample unavailable"}
          {unavailable && lastGood && " · "}
          {lastGood ? (
            <time dateTime={lastGood.snapshot.sampled_at}>
              Last updated {Math.max(0, Math.floor((now - lastGood.receivedAt) / 1000))} s ago
            </time>
          ) : !unavailable && "Waiting for first sample…"}
        </p>
      </div>
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <div className="rounded-md bg-paper px-2 py-1.5">
          <dt className="text-ink-soft">Active requests</dt>
          <dd className="font-medium tabular-nums text-ink">
            {queue ? `${queue.active_requests}${slots > 0 ? ` / ${slots} slots` : ""}` : "not reported"}
          </dd>
          {queue && <dd className="text-ink-soft">{queue.active_chat} chat · {queue.active_resume} résumé · {queue.active_agent} agent</dd>}
        </div>
        <div className="rounded-md bg-paper px-2 py-1.5">
          <dt className="text-ink-soft">Queued requests</dt>
          <dd className="font-medium tabular-nums text-ink">{queue?.queued_requests ?? "not reported"}</dd>
          {queue?.oldest_queue_ms != null && (
            <dd className="text-ink-soft">Oldest waiting {(queue.oldest_queue_ms / 1000).toFixed(1)} s</dd>
          )}
        </div>
        <div className="col-span-2 rounded-md bg-paper px-2 py-1.5 sm:col-span-1">
          <dt className="text-ink-soft">Context reserved</dt>
          <dd className="font-medium tabular-nums text-ink">{queue ? `${number.format(queue.reserved_context_tokens)} tokens` : "not reported"}</dd>
          {limit && (
            <dd className="text-ink-soft">
              {limit} {snapshot ? (snapshot.shared_context ? "shared token limit" : "token limit per request") : "token capacity"}
            </dd>
          )}
          {snapshot?.shared_context && queue && contextTokens && (
            <UsageBar label="Shared context reserved" value={queue.reserved_context_tokens} max={contextTokens} />
          )}
        </div>
      </dl>
      {snapshot && (snapshot.gpus.length ? (
        <div className="grid gap-2 sm:grid-cols-2">
          {snapshot.gpus.map((gpu) => (
            <div key={gpu.index} className="rounded-md border border-rule px-2 py-1.5">
              <h4 className="font-medium text-ink">
                GPU {gpu.index}{gpu.temperature_c != null && ` · ${gpu.temperature_c} °C`}
              </h4>
              <p className="mt-1 text-ink-soft">
                Utilization {gpu.utilization_pct != null ? `${gpu.utilization_pct}%` : "—"}
              </p>
              {gpu.utilization_pct != null && (
                <UsageBar label={`GPU ${gpu.index} utilization`} value={gpu.utilization_pct} max={100} />
              )}
              <p className="text-ink-soft">
                VRAM {gpu.used_mib != null ? `${gib.format(gpu.used_mib / 1024)} GiB` : "—"}
                {gpu.total_mib != null && ` / ${gib.format(gpu.total_mib / 1024)} GiB`}
              </p>
              {gpu.used_mib != null && gpu.total_mib != null && (
                <UsageBar label={`GPU ${gpu.index} VRAM`} value={gpu.used_mib} max={gpu.total_mib} />
              )}
            </div>
          ))}
        </div>
      ) : <p className="text-ink-soft">GPU readings unavailable</p>)}
      {snapshot?.host && <HostRow host={snapshot.host} />}
      <TimingsTable calls={calls} />
    </section>
  );
}
