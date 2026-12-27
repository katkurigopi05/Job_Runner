"use client";

import { useLinkStatus } from "next/link";
import { useLayoutEffect } from "react";
import { LiveWaitingHeadline, useStatusCounts, type StatusCounts } from "@/components/status-stream";

/** Pages that come sooner than this replace the old one directly, with no heading in between. */
const OPENING_AFTER_MS = 40;

/**
 * The pages whose server read is slow enough to notice, with the heading and
 * width each one renders. A page left out keeps the old page until it is ready.
 */
const OPENING: Record<string, { title: string; width?: string }> = {
  "/": { title: "Desk" },
  "/review": { title: "Review queue" },
  "/finish": { title: "Finish", width: "mx-auto max-w-3xl" },
  "/matches": { title: "Matches" },
  "/swipe": { title: "Rate", width: "mx-auto max-w-2xl" },
  "/label": { title: "Grade", width: "mx-auto max-w-2xl" },
  "/ranking": { title: "Ranking" },
  "/applications": { title: "Pipeline" },
  "/resumes": { title: "Résumés" },
  "/tracker": { title: "Tracker" },
  "/setup": { title: "Setup" },
};

function openingFor(href: string) {
  return OPENING[href.split("#")[0]];
}

/**
 * Tells the shell that the link around it was clicked and its page is not here
 * yet. Next ends the pending state itself when the page arrives, another link
 * is clicked, or the reader goes back, so the heading cannot be left behind.
 */
export function LinkOpening({ href, onChange }: { href: string; onChange: (href: string, isOpening: boolean) => void }) {
  const { pending } = useLinkStatus();
  useLayoutEffect(() => {
    if (!pending || !openingFor(href)) return;
    const timer = setTimeout(() => onChange(href, true), OPENING_AFTER_MS);
    return () => {
      clearTimeout(timer);
      onChange(href, false);
    };
  }, [pending, href, onChange]);
  return null;
}

const NO_COUNTS: StatusCounts = { queued: 0, running: 0, needs_review: 0, needs_otp: 0, submitted: 0, failed: 0 };

/**
 * The next page's heading while the server reads that page.
 *
 * It holds no count or status read earlier. The Desk's heading is a count, so
 * it shows only the one the live stream is sending, and its name without it.
 */
export function PageOpening({ href }: { href: string }) {
  const { counts, live } = useStatusCounts(NO_COUNTS);
  const page = openingFor(href);
  if (!page) return null;
  return (
    <div className={`page-opening ${page.width ?? ""}`}>
      {href === "/" && live
        ? <LiveWaitingHeadline initial={counts} />
        : <h1 className="text-display leading-[1.05] tracking-tight">{page.title}</h1>}
      <p role="status" className="mt-3 text-sm text-ink-soft">Reading this page…</p>
    </div>
  );
}
