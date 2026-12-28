import { practiceExportUrl } from "@/lib/anyjob-api";

export function SavePractice({ sessionId }: { sessionId: string }) {
  return (
    <div className="space-y-1 text-sm">
      <p id="any-job-export-description" className="text-ink-soft">
        The JSON file includes the job, your spoken answers as text, the interviewer’s replies,
        any résumé lines used, and feedback when available. It contains no audio.
      </p>
      <a
        href={practiceExportUrl(sessionId)}
        download
        aria-describedby="any-job-export-description"
        className="font-medium underline underline-offset-4"
      >
        Save this practice
      </a>
    </div>
  );
}
