"use client";

import { useEffect, useState } from "react";
import { ApiError, api, type MergedContributions } from "@/lib/api";
import { CITATION_LINK } from "@/lib/external";
import { savedAge } from "@/lib/studio-refresh";

const MINUTE_MS = 60_000;

const DAY = new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeZone: "America/Los_Angeles" });
const CLOCK = new Intl.DateTimeFormat("en-US", {
  dateStyle: "medium", timeStyle: "short", timeZone: "America/Los_Angeles",
});

function ReadAge({ readAt }: { readAt: string }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), MINUTE_MS);
    return () => clearInterval(timer);
  }, []);
  return <>Read from GitHub {savedAge(readAt, now)} ({CLOCK.format(new Date(readAt))}, Pacific time).</>;
}

function Found({ result }: { result: MergedContributions }) {
  const { contributions, found, complete, username, read_at } = result;
  return (
    <div className="space-y-3">
      <p className="text-xs text-ink-soft">
        <ReadAge readAt={read_at} />
        {complete ? null : ` This is not the whole list: GitHub reports ${found.toLocaleString("en-US")}, and only the most recently updated are read.`}
      </p>
      {contributions.length === 0 ? (
        <p className="text-sm text-ink-soft">
          No merged pull requests by {username} in repositories they do not own.
        </p>
      ) : (
        <ul aria-label="Merged pull requests" className="divide-y divide-rule">
          {contributions.map((item) => (
            <li key={item.url} className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 py-3">
              <div className="min-w-0 flex-1 basis-64">
                <a
                  href={item.url}
                  {...CITATION_LINK}
                  className="text-sm text-ink underline-offset-4 [overflow-wrap:anywhere] hover:underline"
                >
                  {item.title}
                </a>
                <p className="font-mono text-xs text-ink-soft [overflow-wrap:anywhere]">{item.repository}</p>
              </div>
              <p className="text-xs text-ink-soft tabular-nums">
                merged {DAY.format(new Date(item.merged_at))}, {item.files_changed.toLocaleString("en-US")}{" "}
                {item.files_changed === 1 ? "file" : "files"} changed
              </p>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Read only when the owner presses the button, and kept only in this tab. */
export function MergedContributionsPanel({ githubUser }: { githubUser: string }) {
  const [username, setUsername] = useState(githubUser);
  const [isReading, setIsReading] = useState(false);
  const [result, setResult] = useState<MergedContributions | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function read(event: React.FormEvent) {
    event.preventDefault();
    setIsReading(true);
    setProblem(null);
    try {
      setResult(await api.mergedContributions(username.trim()));
    } catch (error) {
      // An older list must not stand under a new failure as if it were current.
      setResult(null);
      setProblem(error instanceof ApiError ? error.message : "The contributions could not be read.");
    } finally {
      setIsReading(false);
    }
  }

  return (
    <section aria-labelledby="merged-contributions" className="space-y-4">
      <header className="flex flex-wrap items-end gap-4 border-b border-rule pb-3">
        <div className="max-w-prose">
          <h2 id="merged-contributions" className="text-xl">Merged contributions</h2>
          <p className="mt-1 text-sm text-ink-soft">
            Your merged pull requests in repositories you do not own. To look at only: they are not
            saved, and they never back a résumé line. To put one on your résumé, write it there
            yourself.
          </p>
        </div>
        <form onSubmit={read} className="ml-auto flex flex-wrap items-center gap-2">
          <label htmlFor="contributions-user" className="sr-only">
            GitHub username for contributions
          </label>
          <input
            id="contributions-user"
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            required
            placeholder="GitHub username"
            className="w-36 rounded-[var(--radius)] border border-rule bg-paper px-2 py-1.5 text-sm"
          />
          <button
            type="submit"
            disabled={isReading}
            className="rounded-[var(--radius)] border border-rule px-3 py-2 text-xs text-ink transition-colors hover:bg-paper-high disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ink-soft"
          >
            {isReading ? "Reading GitHub…" : "Read from GitHub"}
          </button>
        </form>
      </header>
      {problem ? <p role="alert" className="text-sm text-stop">{problem}</p> : null}
      {result ? <Found result={result} /> : null}
    </section>
  );
}
