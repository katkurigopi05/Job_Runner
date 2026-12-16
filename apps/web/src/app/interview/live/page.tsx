import { Suspense } from "react";
import { LiveInterviewWorkspace } from "@/components/interview-live/live-workspace";

export default function LiveInterviewPage() {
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
      <Suspense
        fallback={
          <section className="desk-card" role="status">
            <p className="text-sm text-ink-soft">Loading live interview workspace…</p>
          </section>
        }
      >
        <LiveInterviewWorkspace />
      </Suspense>
    </div>
  );
}
