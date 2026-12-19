import { formatShortDate } from "@/lib/interview-live-insights";

export interface TrendDatum {
  label: string;
  dateIso: string;
  value: number | null;
}

export interface TrendChartProps {
  title: string;
  subtitle?: string;
  data: readonly TrendDatum[];
  formatValue: (value: number) => string;
  minY?: number;
  maxY?: number;
  unitLabel?: string;
  testId?: string;
}

const WIDTH = 360;
const HEIGHT = 132;
const PAD_LEFT = 36;
const PAD_RIGHT = 12;
const PAD_TOP = 14;
const PAD_BOTTOM = 24;

/**
 * Simple zero-dependency inline SVG trend chart.
 *
 * Breaks the line cleanly across `null` values so unmeasured sessions do not
 * draw misleading straight segments.
 */
export function TrendChart({
  title,
  subtitle,
  data,
  formatValue,
  minY,
  maxY,
  unitLabel,
  testId,
}: TrendChartProps) {
  const numericValues = data
    .map((point) => point.value)
    .filter((value): value is number => value !== null && Number.isFinite(value));

  const latest = numericValues.length > 0 ? numericValues[numericValues.length - 1] : null;
  const rawMin = numericValues.length > 0 ? Math.min(...numericValues) : 0;
  const rawMax = numericValues.length > 0 ? Math.max(...numericValues) : 1;

  const domainMin = minY !== undefined ? minY : Math.max(0, Math.floor(rawMin * 0.85));
  const domainMaxCandidate = maxY !== undefined ? maxY : Math.ceil(rawMax * 1.15);
  const domainMax = domainMaxCandidate > domainMin ? domainMaxCandidate : domainMin + 1;

  const plotW = WIDTH - PAD_LEFT - PAD_RIGHT;
  const plotH = HEIGHT - PAD_TOP - PAD_BOTTOM;

  function xAt(index: number): number {
    if (data.length <= 1) return PAD_LEFT + plotW / 2;
    return PAD_LEFT + (index / (data.length - 1)) * plotW;
  }

  function yAt(value: number): number {
    const clamped = Math.min(domainMax, Math.max(domainMin, value));
    const ratio = (clamped - domainMin) / (domainMax - domainMin);
    return PAD_TOP + plotH - ratio * plotH;
  }

  // Split contiguous non-null runs into separate SVG path segments.
  const segments: string[] = [];
  let currentSegment: string[] = [];
  data.forEach((point, index) => {
    if (point.value === null || !Number.isFinite(point.value)) {
      if (currentSegment.length > 0) {
        segments.push(currentSegment.join(" "));
        currentSegment = [];
      }
      return;
    }
    const cmd = currentSegment.length === 0 ? "M" : "L";
    currentSegment.push(`${cmd} ${xAt(index).toFixed(1)} ${yAt(point.value).toFixed(1)}`);
  });
  if (currentSegment.length > 0) {
    segments.push(currentSegment.join(" "));
  }

  const midValue = (domainMin + domainMax) / 2;
  const ticks = [domainMin, midValue, domainMax];
  const firstDate = data.length > 0 ? formatShortDate(data[0].dateIso) : "";
  const lastDate = data.length > 1 ? formatShortDate(data[data.length - 1].dateIso) : "";

  const ariaSummary =
    latest !== null
      ? `${title} trend across ${data.length} sessions, latest ${formatValue(latest)}`
      : `${title} trend, no measured values yet`;

  return (
    <section className="desk-card space-y-2" data-testid={testId}>
      <div className="flex items-baseline justify-between gap-2">
        <div>
          <h3 className="text-sm font-medium text-ink">{title}</h3>
          {subtitle ? <p className="text-xs text-ink-faint">{subtitle}</p> : null}
        </div>
        <div className="text-right font-mono tabular-nums">
          <span className="text-sm font-medium text-ink">
            {latest !== null ? formatValue(latest) : "—"}
          </span>
          {unitLabel && latest !== null ? (
            <span className="ml-1 text-xs text-ink-faint">{unitLabel}</span>
          ) : null}
        </div>
      </div>

      {numericValues.length === 0 ? (
        <div className="flex h-[132px] items-center justify-center rounded-lg border border-dashed border-rule bg-paper text-xs text-ink-faint">
          No measured values yet
        </div>
      ) : (
        <svg
          role="img"
          aria-label={ariaSummary}
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          className="h-auto w-full overflow-visible text-brand"
        >
          {ticks.map((tick, idx) => {
            const y = yAt(tick);
            return (
              <g key={idx}>
                <line
                  x1={PAD_LEFT}
                  x2={WIDTH - PAD_RIGHT}
                  y1={y}
                  y2={y}
                  className="stroke-rule"
                  strokeWidth="1"
                />
                <text
                  x={PAD_LEFT - 6}
                  y={y + 3}
                  textAnchor="end"
                  className="fill-ink-faint font-mono text-[9px]"
                >
                  {formatValue(tick)}
                </text>
              </g>
            );
          })}

          {segments.map((d, idx) => (
            <path
              key={idx}
              d={d}
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          ))}

          {data.map((point, index) => {
            if (point.value === null || !Number.isFinite(point.value)) return null;
            return (
              <circle
                key={`${point.dateIso}-${index}`}
                cx={xAt(index)}
                cy={yAt(point.value)}
                r="3"
                className="fill-brand stroke-paper"
                strokeWidth="1.5"
              >
                <title>
                  {formatShortDate(point.dateIso)}: {formatValue(point.value)}
                  {unitLabel ? ` ${unitLabel}` : ""}
                </title>
              </circle>
            );
          })}

          {firstDate ? (
            <text
              x={PAD_LEFT}
              y={HEIGHT - 6}
              textAnchor="start"
              className="fill-ink-faint font-mono text-[9px]"
            >
              {firstDate}
            </text>
          ) : null}
          {lastDate ? (
            <text
              x={WIDTH - PAD_RIGHT}
              y={HEIGHT - 6}
              textAnchor="end"
              className="fill-ink-faint font-mono text-[9px]"
            >
              {lastDate}
            </text>
          ) : null}
        </svg>
      )}
    </section>
  );
}
