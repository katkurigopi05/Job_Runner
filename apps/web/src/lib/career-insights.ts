// Types mirrored by hand from packages/career/contracts.py (section A), plus
// the fetchers and pure formatting/series helpers for /insights. Change both
// files together.

export const SMALL_SAMPLE = 5;
export const MIN_TREND_POINTS = 3;

export type GroupBy = "source" | "company" | "resume" | "role";

export interface ConversionRow {
  key: string;
  submitted: number;
  replied: number;
  interviewing: number;
  offered: number;
  rejected: number;
  median_days_to_reply: number | null;
  /** True when submitted < SMALL_SAMPLE: show counts only, never a percent. */
  small_sample: boolean;
}

export interface ConversionOut {
  by: GroupBy;
  rows: ConversionRow[];
}

export interface SalaryPoint {
  role_family: string;
  month: string; // YYYY-MM
  postings: number;
  median_min_yearly: number | null;
  median_max_yearly: number | null;
}

export interface SkillPoint {
  skill: string;
  week: string; // ISO week start, YYYY-MM-DD
  postings: number;
  backed_by_base_resume: boolean;
}

export const GROUP_BY_OPTIONS: readonly GroupBy[] = ["source", "company", "resume", "role"];

export const GROUP_BY_LABELS: Record<GroupBy, string> = {
  source: "Source",
  company: "Company",
  resume: "Résumé",
  role: "Role family",
};

/** A group under SMALL_SAMPLE always stays counts, never a percentage. */
export function isSmallSample(row: Pick<ConversionRow, "submitted" | "small_sample">): boolean {
  return row.small_sample || row.submitted < SMALL_SAMPLE;
}

/** Format one stage count as "3 of 4" when the sample is small, else a percent. */
export function formatConversionCell(
  count: number,
  row: Pick<ConversionRow, "submitted" | "small_sample">,
): string {
  if (row.submitted <= 0 || isSmallSample(row)) {
    return `${count} of ${row.submitted}`;
  }
  const pct = Math.round((count / row.submitted) * 100);
  return `${pct}%`;
}

export function formatMedianDays(days: number | null): string {
  if (days === null || !Number.isFinite(days)) return "—";
  const rounded = Math.round(days * 10) / 10;
  const formatted = rounded.toLocaleString("en-US", { maximumFractionDigits: 1 });
  return rounded === 1 ? "1 day" : `${formatted} days`;
}

export function hasEnoughTrendPoints(points: readonly unknown[]): boolean {
  return points.length >= MIN_TREND_POINTS;
}

export function salaryMidpoint(point: SalaryPoint): number | null {
  if (point.median_min_yearly !== null && point.median_max_yearly !== null) {
    return (point.median_min_yearly + point.median_max_yearly) / 2;
  }
  return point.median_min_yearly ?? point.median_max_yearly;
}

export interface SalarySeries {
  role_family: string;
  points: SalaryPoint[];
  plottablePoints: { point: SalaryPoint; mid: number; min: number; max: number }[];
  canDrawLine: boolean;
  totalPostings: number;
}

export function groupSalaryByRole(points: readonly SalaryPoint[]): SalarySeries[] {
  const byRole = new Map<string, SalaryPoint[]>();
  for (const point of points) {
    const bucket = byRole.get(point.role_family);
    if (bucket) bucket.push(point);
    else byRole.set(point.role_family, [point]);
  }
  return Array.from(byRole.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([role_family, raw]) => {
      const sorted = [...raw].sort((a, b) => a.month.localeCompare(b.month));
      const plottablePoints = sorted.flatMap((point) => {
        const mid = salaryMidpoint(point);
        if (mid === null) return [];
        const min = point.median_min_yearly ?? mid;
        const max = point.median_max_yearly ?? mid;
        return [{ point, mid, min, max }];
      });
      return {
        role_family,
        points: sorted,
        plottablePoints,
        canDrawLine: hasEnoughTrendPoints(plottablePoints),
        totalPostings: sorted.reduce((sum, item) => sum + item.postings, 0),
      };
    });
}

export interface SkillSeries {
  skill: string;
  points: SkillPoint[];
  backed_by_base_resume: boolean;
  canDrawLine: boolean;
  totalPostings: number;
  latestPostings: number;
}

export function groupSkillsByName(points: readonly SkillPoint[]): SkillSeries[] {
  const bySkill = new Map<string, SkillPoint[]>();
  for (const point of points) {
    const bucket = bySkill.get(point.skill);
    if (bucket) bucket.push(point);
    else bySkill.set(point.skill, [point]);
  }
  return Array.from(bySkill.entries())
    .map(([skill, raw]) => {
      const sorted = [...raw].sort((a, b) => a.week.localeCompare(b.week));
      const latest = sorted[sorted.length - 1];
      return {
        skill,
        points: sorted,
        backed_by_base_resume: sorted.some((item) => item.backed_by_base_resume),
        canDrawLine: hasEnoughTrendPoints(sorted),
        totalPostings: sorted.reduce((sum, item) => sum + item.postings, 0),
        latestPostings: latest ? latest.postings : 0,
      };
    })
    .sort((a, b) => b.totalPostings - a.totalPostings || a.skill.localeCompare(b.skill));
}

export function formatYearlySalary(amount: number | null): string {
  if (amount === null || !Number.isFinite(amount)) return "—";
  return `$${Math.round(amount).toLocaleString("en-US")}`;
}

export function formatShortSalary(amount: number): string {
  if (amount >= 1000) {
    const k = Math.round(amount / 1000);
    return `$${k}k`;
  }
  return `$${Math.round(amount)}`;
}

export class CareerInsightsApiError extends Error {
  status: number;
  code: string | null;

  constructor(message: string, status: number, code: string | null = null) {
    super(message);
    this.name = "CareerInsightsApiError";
    this.status = status;
    this.code = code;
  }
}

async function insightsFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api/analytics${path}`, { cache: "no-store", ...init });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const code = typeof body?.error?.code === "string" ? body.error.code : null;
    const message = typeof body?.error?.message === "string" ? body.error.message : "";
    throw new CareerInsightsApiError(message || `Request failed (${res.status})`, res.status, code);
  }
  return body as T;
}

export function fetchConversion(by: GroupBy, signal?: AbortSignal): Promise<ConversionOut> {
  return insightsFetch<ConversionOut>(`/conversion?by=${encodeURIComponent(by)}`, { signal });
}

export function fetchSalaryTrends(signal?: AbortSignal): Promise<SalaryPoint[]> {
  return insightsFetch<SalaryPoint[]>("/trends/salary", { signal });
}

export function fetchSkillTrends(signal?: AbortSignal): Promise<SkillPoint[]> {
  return insightsFetch<SkillPoint[]>("/trends/skills", { signal });
}
