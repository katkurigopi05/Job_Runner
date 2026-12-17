"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { TrendChart } from "@/components/interview-live/trend-chart";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { INTERVIEW_TYPE_LABELS } from "@/lib/interview-live";
import {
  MIN_ANSWERS_FOR_WEAKNESS,
  WEAKNESS_LABELS,
  fetchInterviewAnalytics,
  formatFillersRate,
  formatPercent,
  formatWeaknessValue,
  formatWpm,
  type InterviewAnalytics,
} from "@/lib/interview-live-insights";

export function InterviewAnalyticsView() {
  const [data, setData] = useState<InterviewAnalytics | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await fetchInterviewAnalytics();
      setData(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load interview analytics.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (loading) {
    return (
      <section className="desk-card">
        <p role="status" className="text-sm text-ink-soft">
          Loading interview analytics…
        </p>
      </section>
    );
  }

  if (error) {
    return (
      <section className="desk-card space-y-3">
        <p role="alert" className="aside aside-stop py-1 text-sm text-stop">
          {error}
        </p>
        <Button variant="secondary" size="sm" onClick={() => void load()}>
          Retry
        </Button>
      </section>
    );
  }

  if (!data || data.sessions === 0) {
    return (
      <section className="desk-card space-y-3 py-6" data-testid="analytics-empty">
        <h2 className="text-base font-medium text-ink">No completed sessions yet</h2>
        <p className="max-w-xl text-sm text-ink-soft">
          Finish a live mock interview to track speaking pace, filler rate, STAR structure, and
          answered share over time.
        </p>
        <Link
          href="/interview/live"
          className="primary-action inline-flex items-center text-xs"
        >
          Start a mock interview
        </Link>
      </section>
    );
  }

  const wpmSeries = data.trend.map((pt) => ({
    label: pt.session_id,
    dateIso: pt.finished_at,
    value: pt.words_per_minute,
  }));
  const fillersSeries = data.trend.map((pt) => ({
    label: pt.session_id,
    dateIso: pt.finished_at,
    value: pt.fillers_per_100_words,
  }));
  const starSeries = data.trend.map((pt) => ({
    label: pt.session_id,
    dateIso: pt.finished_at,
    value: pt.star_complete_share !== null ? pt.star_complete_share * 100 : null,
  }));
  const answeredSeries = data.trend.map((pt) => ({
    label: pt.session_id,
    dateIso: pt.finished_at,
    value: pt.answered_share * 100,
  }));

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3 font-mono text-xs text-ink-soft tabular-nums">
          <span className="rounded-lg border border-rule bg-paper-high px-3 py-1.5 text-ink">
            {data.sessions} {data.sessions === 1 ? "session" : "sessions"}
          </span>
          <span className="rounded-lg border border-rule bg-paper-high px-3 py-1.5 text-ink">
            {data.answers} {data.answers === 1 ? "answer" : "answers"}
          </span>
          <span>Showing up to {data.trend.length} recent completed sessions</span>
        </div>
        <Link href="/interview/learning" className="text-xs font-medium text-brand hover:underline">
          Open learning plan
        </Link>
      </div>

      <section aria-labelledby="analytics-trends-heading" className="space-y-3">
        <h2 id="analytics-trends-heading" className="text-base font-medium text-ink">
          Delivery trends
        </h2>
        <div className="grid gap-4 md:grid-cols-2">
          <TrendChart
            title="Words per minute"
            subtitle="Average speaking pace per completed session"
            data={wpmSeries}
            formatValue={(v) => String(Math.round(v))}
            unitLabel="WPM"
            testId="trend-wpm"
          />
          <TrendChart
            title="Fillers per 100 words"
            subtitle="Lower is cleaner; typed answers are omitted"
            data={fillersSeries}
            formatValue={(v) => v.toFixed(1)}
            minY={0}
            testId="trend-fillers"
          />
          <TrendChart
            title="STAR complete share"
            subtitle="Behavioral answers covering situation, task, action, and result"
            data={starSeries}
            formatValue={(v) => `${Math.round(v)}%`}
            minY={0}
            maxY={100}
            testId="trend-star"
          />
          <TrendChart
            title="Answered share"
            subtitle="Questions answered rather than skipped"
            data={answeredSeries}
            formatValue={(v) => `${Math.round(v)}%`}
            minY={0}
            maxY={100}
            testId="trend-answered"
          />
        </div>
      </section>

      <section aria-labelledby="analytics-weakest-heading" className="space-y-3">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 id="analytics-weakest-heading" className="text-base font-medium text-ink">
            Focus areas
          </h2>
          <p className="text-xs text-ink-faint">
            Ranked from furthest off target across measured answers
          </p>
        </div>

        {data.weakest.length === 0 ? (
          <div className="desk-card text-sm text-ink-soft" data-testid="analytics-weakest-empty">
            {data.answers < MIN_ANSWERS_FOR_WEAKNESS
              ? `Record at least ${MIN_ANSWERS_FOR_WEAKNESS} completed answers (${data.answers} so far) to surface focus areas.`
              : "No recurring weaknesses detected across your recent answers."}
          </div>
        ) : (
          <div className="grid gap-4 md:grid-cols-3" data-testid="analytics-weakest-list">
            {data.weakest.map((item) => (
              <article key={item.category} className="desk-card space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="text-sm font-medium text-ink">
                    {WEAKNESS_LABELS[item.category]}
                  </h3>
                  <Badge variant="attn">{formatWeaknessValue(item)}</Badge>
                </div>
                <p className="text-xs text-ink-soft">Target: {item.target}</p>
                <p className="font-mono text-xs text-ink-faint tabular-nums">
                  Based on {item.over_answers}{" "}
                  {item.over_answers === 1 ? "answer" : "answers"}
                </p>
              </article>
            ))}
          </div>
        )}
      </section>

      <section aria-labelledby="analytics-by-type-heading" className="space-y-3">
        <h2 id="analytics-by-type-heading" className="text-base font-medium text-ink">
          By interview type
        </h2>
        <div className="desk-card overflow-x-auto p-0">
          <table className="w-full text-left text-sm" data-testid="analytics-by-type-table">
            <thead className="border-b border-rule bg-paper-high text-xs text-ink-faint">
              <tr>
                <th scope="col" className="px-4 py-2.5 font-medium">
                  Type
                </th>
                <th scope="col" className="px-4 py-2.5 text-right font-medium">
                  Sessions
                </th>
                <th scope="col" className="px-4 py-2.5 text-right font-medium">
                  Answers
                </th>
                <th scope="col" className="px-4 py-2.5 text-right font-medium">
                  WPM
                </th>
                <th scope="col" className="px-4 py-2.5 text-right font-medium">
                  Fillers / 100w
                </th>
                <th scope="col" className="px-4 py-2.5 text-right font-medium">
                  Answered
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-rule tabular-nums">
              {data.by_type.map((row) => (
                <tr key={row.interview_type}>
                  <td className="px-4 py-2.5 font-medium text-ink">
                    {INTERVIEW_TYPE_LABELS[row.interview_type]}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-xs text-ink-soft">
                    {row.sessions}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-xs text-ink-soft">
                    {row.answers}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-xs text-ink-soft">
                    {formatWpm(row.words_per_minute)}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-xs text-ink-soft">
                    {formatFillersRate(row.fillers_per_100_words)}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-xs text-ink-soft">
                    {formatPercent(row.answered_share)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
