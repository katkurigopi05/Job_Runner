"use client";

import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import {
  MIN_TREND_POINTS,
  fetchSalaryTrends,
  formatShortSalary,
  formatYearlySalary,
  groupSalaryByRole,
  type SalarySeries,
} from "@/lib/career-insights";

const WIDTH = 360;
const HEIGHT = 150;
const PAD = { top: 14, right: 16, bottom: 26, left: 52 };

export function SalaryTrendsSection() {
  const salary = useQuery({
    queryKey: ["career-insights", "salary"],
    queryFn: ({ signal }) => fetchSalaryTrends(signal),
    retry: false,
  });

  const series = salary.data ? groupSalaryByRole(salary.data) : [];

  return (
    <section aria-labelledby="insights-salary-heading" className="space-y-4">
      <div className="space-y-1">
        <h2 id="insights-salary-heading" className="text-lg font-medium text-ink">
          Salary trends
        </h2>
        <p className="text-sm text-ink-soft">
          Employers&apos; posted salary ranges, normalised to a yearly figure by role family and
          month.
        </p>
      </div>

      {salary.isError ? (
        <div role="alert" className="aside aside-stop space-y-2 text-sm">
          <p>Could not load salary trends: {salary.error.message}</p>
          <Button size="sm" onClick={() => void salary.refetch()}>
            Try again
          </Button>
        </div>
      ) : salary.isPending ? (
        <p className="desk-card text-sm text-ink-faint">Loading salary trends…</p>
      ) : series.length === 0 ? (
        <p className="desk-card text-sm text-ink-soft">
          No posted salary ranges recorded yet.
        </p>
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          {series.map((item) => (
            <SalaryRoleCard key={item.role_family} series={item} />
          ))}
        </div>
      )}
    </section>
  );
}

function SalaryRoleCard({ series }: { series: SalarySeries }) {
  const pts = series.plottablePoints;
  const latest = pts[pts.length - 1];
  const plotW = WIDTH - PAD.left - PAD.right;
  const plotH = HEIGHT - PAD.top - PAD.bottom;

  let yMin = 0;
  let yMax = 100000;
  if (pts.length > 0) {
    const rawMin = Math.min(...pts.map((p) => p.min));
    const rawMax = Math.max(...pts.map((p) => p.max));
    if (rawMin === rawMax) {
      const margin = Math.max(5000, rawMax * 0.1);
      yMin = Math.max(0, rawMin - margin);
      yMax = rawMax + margin;
    } else {
      const span = rawMax - rawMin;
      yMin = Math.max(0, rawMin - span * 0.12);
      yMax = rawMax + span * 0.12;
    }
  }

  const xAt = (index: number) =>
    pts.length <= 1 ? PAD.left + plotW / 2 : PAD.left + (index / (pts.length - 1)) * plotW;
  const yAt = (value: number) =>
    PAD.top + plotH - ((value - yMin) / Math.max(1, yMax - yMin)) * plotH;

  const midLine = pts.map((p, index) => `${xAt(index).toFixed(1)},${yAt(p.mid).toFixed(1)}`).join(" ");
  const hasRangeBand = pts.some((p) => p.min !== p.max);
  const bandPoints = hasRangeBand
    ? [
        ...pts.map((p, index) => `${xAt(index).toFixed(1)},${yAt(p.max).toFixed(1)}`),
        ...pts
          .map((p, index) => `${xAt(index).toFixed(1)},${yAt(p.min).toFixed(1)}`)
          .reverse(),
      ].join(" ")
    : "";

  const firstMonth = pts[0]?.point.month ?? series.points[0]?.month ?? "";
  const lastMonth =
    pts[pts.length - 1]?.point.month ?? series.points[series.points.length - 1]?.month ?? "";

  return (
    <article
      data-role-family={series.role_family}
      className="space-y-3 rounded-lg border border-rule bg-paper-raised p-4"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h3 className="text-sm font-medium text-ink">{series.role_family}</h3>
          <p className="text-xs text-ink-faint">
            {series.totalPostings.toLocaleString("en-US")}{" "}
            {series.totalPostings === 1 ? "posting" : "postings"} across{" "}
            {series.points.length} {series.points.length === 1 ? "month" : "months"}
          </p>
        </div>
        {latest ? (
          <p className="font-mono text-xs tabular-nums text-ink-soft">
            {formatYearlySalary(latest.point.median_min_yearly)} –{" "}
            {formatYearlySalary(latest.point.median_max_yearly)}
          </p>
        ) : null}
      </div>

      {pts.length === 0 ? (
        <p className="text-xs text-ink-faint">No yearly salary figures in these months.</p>
      ) : (
        <figure className="space-y-1.5">
          <svg
            viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
            role="img"
            aria-label={`${series.role_family} posted yearly salary trend across ${pts.length} ${
              pts.length === 1 ? "month" : "months"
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
              {formatShortSalary(yMax)}
            </text>
            <text
              x={PAD.left - 6}
              y={PAD.top + plotH + 3}
              textAnchor="end"
              fill="var(--color-ink-faint)"
              fontSize="10"
              fontFamily="var(--font-mono)"
            >
              {formatShortSalary(yMin)}
            </text>

            {series.canDrawLine && hasRangeBand ? (
              <polygon points={bandPoints} fill="var(--color-data)" fillOpacity="0.14" />
            ) : null}
            {series.canDrawLine ? (
              <polyline
                data-trend-line="true"
                fill="none"
                stroke="var(--color-data)"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                points={midLine}
              />
            ) : null}

            {pts.map((p, index) => (
              <circle
                key={p.point.month}
                cx={xAt(index)}
                cy={yAt(p.mid)}
                r="3.5"
                fill="var(--color-data)"
              >
                <title>
                  {`${p.point.month}: ${formatYearlySalary(p.point.median_min_yearly)} – ${formatYearlySalary(p.point.median_max_yearly)} (${p.point.postings} postings)`}
                </title>
              </circle>
            ))}

            {firstMonth ? (
              <text
                x={PAD.left}
                y={HEIGHT - 6}
                textAnchor="start"
                fill="var(--color-ink-faint)"
                fontSize="10"
                fontFamily="var(--font-mono)"
              >
                {firstMonth}
              </text>
            ) : null}
            {lastMonth && lastMonth !== firstMonth ? (
              <text
                x={WIDTH - PAD.right}
                y={HEIGHT - 6}
                textAnchor="end"
                fill="var(--color-ink-faint)"
                fontSize="10"
                fontFamily="var(--font-mono)"
              >
                {lastMonth}
              </text>
            ) : null}
          </svg>
          {!series.canDrawLine ? (
            <figcaption className="text-xs text-ink-faint">
              Fewer than {MIN_TREND_POINTS} months of salary data — points shown without a trend
              line.
            </figcaption>
          ) : null}
        </figure>
      )}
    </article>
  );
}
