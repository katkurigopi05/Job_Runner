"use client";

import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import {
  MIN_TREND_POINTS,
  fetchSkillTrends,
  groupSkillsByName,
  type SkillSeries,
} from "@/lib/career-insights";

const WIDTH = 320;
const HEIGHT = 110;
const PAD = { top: 12, right: 14, bottom: 24, left: 36 };

export function SkillTrendsSection() {
  const skills = useQuery({
    queryKey: ["career-insights", "skills"],
    queryFn: ({ signal }) => fetchSkillTrends(signal),
    retry: false,
  });

  const series = skills.data ? groupSkillsByName(skills.data) : [];

  return (
    <section aria-labelledby="insights-skills-heading" className="space-y-4">
      <div className="space-y-1">
        <h2 id="insights-skills-heading" className="text-lg font-medium text-ink">
          Skill trends
        </h2>
        <p className="text-sm text-ink-soft">
          Weekly open in-area postings per skill, marked when backed by your base résumé.
        </p>
      </div>

      {skills.isError ? (
        <div role="alert" className="aside aside-stop space-y-2 text-sm">
          <p>Could not load skill trends: {skills.error.message}</p>
          <Button size="sm" onClick={() => void skills.refetch()}>
            Try again
          </Button>
        </div>
      ) : skills.isPending ? (
        <p className="desk-card text-sm text-ink-faint">Loading skill trends…</p>
      ) : series.length === 0 ? (
        <p className="desk-card text-sm text-ink-soft">
          No weekly skill trends recorded yet.
        </p>
      ) : (
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          {series.map((item) => (
            <SkillTrendCard key={item.skill} series={item} />
          ))}
        </div>
      )}
    </section>
  );
}

function SkillTrendCard({ series }: { series: SkillSeries }) {
  const pts = series.points;
  const plotW = WIDTH - PAD.left - PAD.right;
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  const yMax = Math.max(1, ...pts.map((p) => p.postings));

  const xAt = (index: number) =>
    pts.length <= 1 ? PAD.left + plotW / 2 : PAD.left + (index / (pts.length - 1)) * plotW;
  const yAt = (value: number) => PAD.top + plotH - (value / yMax) * plotH;

  const polylinePoints = pts
    .map((p, index) => `${xAt(index).toFixed(1)},${yAt(p.postings).toFixed(1)}`)
    .join(" ");

  const firstWeek = pts[0]?.week ?? "";
  const lastWeek = pts[pts.length - 1]?.week ?? "";

  return (
    <article
      data-skill={series.skill}
      data-resume-backed={series.backed_by_base_resume ? "true" : "false"}
      className="space-y-3 rounded-lg border border-rule bg-paper-raised p-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="space-y-1">
          <h3 className="text-sm font-medium text-ink">{series.skill}</h3>
          <p className="font-mono text-xs tabular-nums text-ink-faint">
            {series.latestPostings.toLocaleString("en-US")} latest week ·{" "}
            {series.totalPostings.toLocaleString("en-US")} total
          </p>
        </div>
        {series.backed_by_base_resume ? (
          <span className="rounded bg-go-soft px-2 py-0.5 text-xs font-medium text-go">
            Backed by your résumé
          </span>
        ) : (
          <span className="rounded bg-paper-high px-2 py-0.5 text-xs text-ink-faint">
            Not on base résumé
          </span>
        )}
      </div>

      <figure className="space-y-1.5">
        <svg
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          role="img"
          aria-label={`${series.skill} weekly postings across ${pts.length} ${
            pts.length === 1 ? "week" : "weeks"
          }`}
          className="h-auto w-full overflow-visible"
        >
          <line
            x1={PAD.left}
            y1={PAD.top}
            x2={WIDTH - PAD.right}
            y2={PAD.top}
            stroke="var(--color-rule)"
            strokeWidth="1"
          />
          <line
            x1={PAD.left}
            y1={PAD.top + plotH}
            x2={WIDTH - PAD.right}
            y2={PAD.top + plotH}
            stroke="var(--color-rule)"
            strokeWidth="1"
          />
          <text
            x={PAD.left - 6}
            y={PAD.top + 4}
            textAnchor="end"
            fill="var(--color-ink-faint)"
            fontSize="10"
            fontFamily="var(--font-mono)"
          >
            {yMax.toLocaleString("en-US")}
          </text>
          <text
            x={PAD.left - 6}
            y={PAD.top + plotH + 3}
            textAnchor="end"
            fill="var(--color-ink-faint)"
            fontSize="10"
            fontFamily="var(--font-mono)"
          >
            0
          </text>

          {series.canDrawLine ? (
            <polyline
              data-trend-line="true"
              fill="none"
              stroke="var(--color-data)"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              points={polylinePoints}
            />
          ) : null}

          {pts.map((p, index) => (
            <circle
              key={p.week}
              cx={xAt(index)}
              cy={yAt(p.postings)}
              r="3"
              fill="var(--color-data)"
            >
              <title>{`${p.week}: ${p.postings} postings`}</title>
            </circle>
          ))}

          {firstWeek ? (
            <text
              x={PAD.left}
              y={HEIGHT - 5}
              textAnchor="start"
              fill="var(--color-ink-faint)"
              fontSize="10"
              fontFamily="var(--font-mono)"
            >
              {firstWeek}
            </text>
          ) : null}
          {lastWeek && lastWeek !== firstWeek ? (
            <text
              x={WIDTH - PAD.right}
              y={HEIGHT - 5}
              textAnchor="end"
              fill="var(--color-ink-faint)"
              fontSize="10"
              fontFamily="var(--font-mono)"
            >
              {lastWeek}
            </text>
          ) : null}
        </svg>
        {!series.canDrawLine ? (
          <figcaption className="text-xs text-ink-faint">
            Fewer than {MIN_TREND_POINTS} weeks of data — points shown without a trend line.
          </figcaption>
        ) : null}
      </figure>
    </article>
  );
}
