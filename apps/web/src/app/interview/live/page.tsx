import { LiveInterviewWorkspace } from "@/components/interview-live/live-workspace";

import { livePageData } from "@/lib/interview-page-data";

export default async function LiveInterviewPage({ searchParams }: {
  searchParams: Promise<{ session?: string | string[] }>;
}) {
  const { session } = await searchParams;
  const sessionId = (Array.isArray(session) ? session[0] : session)?.trim();
  const initial = await livePageData(Boolean(sessionId));
  return (
    <div className="space-y-6">
      <header className="space-y-1">
        <p className="desk-eyebrow">Local spoken mock interview · faster-whisper</p>
        <h1>Live Interview</h1>
        <p className="desk-subtitle">
          Practise a full spoken interview on this machine using local system voices and on-device
          streaming transcription, with pause, transcript correction, and delivery metrics.
        </p>
      </header>
      <LiveInterviewWorkspace initial={initial} />
    </div>
  );
}
