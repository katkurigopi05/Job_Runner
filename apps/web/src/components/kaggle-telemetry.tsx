"use client";

import { useEffect, useState } from "react";

interface QueueMetrics {
  active_requests: number;
  active_chat: number;
  active_resume: number;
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

interface Snapshot {
  model: string;
  shared_context: boolean;
  sampled_at: string;
  queue: QueueMetrics | null;
  gpus: GpuMetrics[];
}

const REFRESH_MS = 5000;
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

export function KaggleTelemetry({
  model, slots, contextTokens,
}: {
  model: string | null;
  slots: number;
  contextTokens: number | null;
}) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>();

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function sample() {
      if (document.visibilityState === "visible") {
        try {
          const response = await fetch("/api/chat/kaggle/metrics", {
            cache: "no-store",
            signal: controller.signal,
          });
          const body: Snapshot | null = response.ok ? await response.json() : null;
          if (!controller.signal.aborted) setSnapshot(body?.model === model ? body : null);
        } catch {
          if (!controller.signal.aborted) setSnapshot(null);
        }
      }
      if (!controller.signal.aborted) timer = setTimeout(() => void sample(), REFRESH_MS);
    }
    timer = setTimeout(() => void sample(), 0);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [model]);

  const queue = snapshot?.queue;
  const reserved = queue ? number.format(queue.reserved_context_tokens) : "—";
  const limit = contextTokens ? number.format(contextTokens) : null;
  return (
    <section aria-label="Kaggle live metrics" className="space-y-2 rounded-lg border border-rule p-2.5 text-xs">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3">
        <h3 className="font-medium text-ink">Live GPU &amp; inference</h3>
        <p className="text-ink-soft">
          {snapshot ? (
            <>Updated <time dateTime={snapshot.sampled_at}>{new Date(snapshot.sampled_at).toLocaleTimeString()}</time></>
          ) : snapshot === undefined ? "Waiting for first sample…" : "Live sample unavailable"}
        </p>
      </div>
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <div className="rounded-md bg-paper px-2 py-1.5">
          <dt className="text-ink-soft">Active requests</dt>
          <dd className="font-medium tabular-nums text-ink">
            {queue?.active_requests ?? "—"}{slots > 0 ? ` / ${slots} slots` : ""}
          </dd>
          {queue && <dd className="text-ink-soft">{queue.active_chat} chat · {queue.active_resume} résumé</dd>}
        </div>
        <div className="rounded-md bg-paper px-2 py-1.5">
          <dt className="text-ink-soft">Queued requests</dt>
          <dd className="font-medium tabular-nums text-ink">{queue?.queued_requests ?? "—"}</dd>
          {queue?.oldest_queue_ms != null && (
            <dd className="text-ink-soft">Oldest waiting {(queue.oldest_queue_ms / 1000).toFixed(1)} s</dd>
          )}
        </div>
        <div className="col-span-2 rounded-md bg-paper px-2 py-1.5 sm:col-span-1">
          <dt className="text-ink-soft">Context reserved</dt>
          <dd className="font-medium tabular-nums text-ink">{reserved} tokens</dd>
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
    </section>
  );
}
