"use client";

import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import {
  calendarApi,
  eventWhen,
  icsBlocker,
  type CalendarEventOut,
  type CalendarSourceOut,
} from "@/lib/calendar";

const INPUT = "min-w-0 flex-1 rounded-lg border border-rule bg-paper px-3 py-2 text-sm text-ink";
const KEYS = { events: ["calendar", "events"], source: ["calendar", "source"] } as const;

function errorText(...errors: unknown[]): string | null {
  const first = errors.find((error) => error instanceof Error);
  return first instanceof Error ? first.message : null;
}

function EventRow({
  event,
  onLink,
}: {
  event: CalendarEventOut;
  onLink: (id: string, applicationId: string | null) => void;
}) {
  return (
    <li className="flex flex-wrap items-baseline gap-x-4 gap-y-1 py-3">
      <span className="font-mono text-xs tabular-nums text-ink-soft">{eventWhen(event)}</span>
      <span className="min-w-0 flex-1 truncate text-sm">
        {event.summary}
        {event.location ? <span className="text-ink-faint"> · {event.location}</span> : null}
      </span>
      {event.application_id ? (
        <span className="flex items-baseline gap-2 text-xs">
          <Link href={`/applications/${event.application_id}`} className="underline-offset-4 hover:underline">
            linked application
          </Link>
          <Button type="button" variant="ghost" size="sm" onClick={() => onLink(event.id, null)}>Unlink</Button>
        </span>
      ) : event.suggested_application_id ? (
        <span className="flex items-baseline gap-2 text-xs text-attn">
          Interview for an open application?
          <Button type="button" variant="accent" size="sm"
            onClick={() => onLink(event.id, event.suggested_application_id)}>
            Link it
          </Button>
        </span>
      ) : null}
    </li>
  );
}

function SourceControls({ source }: { source: CalendarSourceOut | undefined }) {
  const queryClient = useQueryClient();
  const [file, setFile] = useState<File | null>(null);
  const [url, setUrl] = useState("");
  const [note, setNote] = useState<string | null>(null);
  const done = () => queryClient.invalidateQueries({ queryKey: ["calendar"] });

  const upload = useMutation({
    mutationFn: calendarApi.upload,
    onSuccess: (result) => { setNote(`${result.stored} events read.`); setFile(null); void done(); },
  });
  const save = useMutation({
    mutationFn: calendarApi.setSource,
    onSuccess: () => { setUrl(""); setNote("Address saved. It is kept in the vault and not shown again."); void done(); },
  });
  const clear = useMutation({ mutationFn: calendarApi.clearSource, onSuccess: () => void done() });
  const refresh = useMutation({ mutationFn: calendarApi.refresh, onSuccess: () => void done() });

  const blocker = icsBlocker(file);
  const failure = errorText(upload.error, save.error, clear.error, refresh.error);

  function submitUrl(event: FormEvent) {
    event.preventDefault();
    if (url.trim()) save.mutate(url.trim());
  }

  return (
    <details className="text-sm">
      <summary className="cursor-pointer text-xs text-ink-soft">Calendar source</summary>
      <div className="mt-3 space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <input aria-label="Calendar file (.ics)" type="file" accept=".ics,text/calendar"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)} className="text-xs" />
          <Button type="button" size="sm" disabled={Boolean(blocker) || upload.isPending}
            onClick={() => file && upload.mutate(file)}>
            Upload .ics
          </Button>
        </div>
        {source?.configured ? (
          <div className="flex flex-wrap items-center gap-2 text-xs text-ink-soft">
            <span>Private address set{source.last_refreshed_at ? `, read ${new Date(source.last_refreshed_at).toLocaleString("en-US", { timeZone: "America/Los_Angeles", timeZoneName: "short" })}` : ""}.</span>
            <Button type="button" size="sm" disabled={refresh.isPending} onClick={() => refresh.mutate()}>Refresh</Button>
            <Button type="button" size="sm" variant="ghost" onClick={() => clear.mutate()}>Remove address</Button>
            {source.last_error ? <span className="text-stop">{source.last_error}</span> : null}
          </div>
        ) : (
          <form onSubmit={submitUrl} className="flex flex-wrap items-center gap-2">
            <input aria-label="Private iCal address" type="password" autoComplete="off" placeholder="https://…/basic.ics"
              className={INPUT} value={url} onChange={(e) => setUrl(e.target.value)} />
            <Button type="submit" size="sm" disabled={!url.trim() || save.isPending}>Save address</Button>
          </form>
        )}
        <p className="text-xs text-ink-faint">Read-only: nothing is ever written to your calendar. Read at most every 30 minutes.</p>
        {note ? <p className="text-xs text-go">{note}</p> : null}
        {failure ? <p role="alert" className="text-xs text-stop">{failure}</p> : null}
      </div>
    </details>
  );
}

export function CalendarPanel() {
  const queryClient = useQueryClient();
  const events = useQuery({ queryKey: KEYS.events, queryFn: calendarApi.events });
  const source = useQuery({ queryKey: KEYS.source, queryFn: calendarApi.source });
  const link = useMutation({
    mutationFn: ({ id, applicationId }: { id: string; applicationId: string | null }) => calendarApi.link(id, applicationId),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: KEYS.events }),
  });
  const failure = errorText(events.error, link.error);

  return (
    <section aria-labelledby="calendar-upcoming" className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-3 border-b border-rule pb-3">
        <h2 id="calendar-upcoming" className="text-xl">Upcoming</h2>
        <span className="text-xs text-ink-faint">calendar · Pacific Time</span>
      </div>
      {failure ? <p role="alert" className="text-sm text-stop">{failure}</p> : null}
      {events.data && events.data.length > 0 ? (
        <ul className="divide-y divide-rule">
          {events.data.map((event) => (
            <EventRow key={event.id} event={event} onLink={(id, applicationId) => link.mutate({ id, applicationId })} />
          ))}
        </ul>
      ) : events.isSuccess ? (
        <p className="text-sm text-ink-faint">No calendar events in the next 60 days. Upload an .ics export below.</p>
      ) : null}
      <SourceControls source={source.data} />
    </section>
  );
}
