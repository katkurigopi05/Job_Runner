// Types mirrored by hand from packages/career/contracts.py (§C Offers), plus the
// fetchers and the arithmetic the /offers page shows. Change both files together.
// Offers never leave this machine: nothing here talks to a model or the assistant.

export type WorkArrangement = "onsite" | "hybrid" | "remote";

export interface OfferIn {
  company: string;
  title: string;
  application_id: string | null;
  /** Decimal strings, as the API sends them. */
  base: string;
  bonus_target_pct: string;
  equity_per_year: string;
  sign_on: string;
  currency: string;
  location: string | null;
  work_arrangement: WorkArrangement | null;
  pto_days: number | null;
  start_date: string | null;
  /** A date in Pacific Time, YYYY-MM-DD. */
  deadline: string | null;
  notes: string;
}

export interface OfferOut extends OfferIn {
  id: string;
  first_year_total: string;
  steady_state_total: string;
  created_at: string;
  updated_at: string;
}

export interface Criterion {
  name: string;
  weight: number;
}

export interface MatrixRow {
  offer_id: string;
  weighted_total: number;
  scores: Record<string, number>;
}

export const MIN_SCORE = 1;
export const MAX_SCORE = 5;
export const MAX_CRITERIA = 12;
export const DEFAULT_CRITERIA: Criterion[] = [
  { name: "pay", weight: 3 },
  { name: "growth", weight: 3 },
  { name: "commute", weight: 2 },
  { name: "team", weight: 2 },
];

export const EMPTY_OFFER: OfferIn = {
  company: "", title: "", application_id: null, base: "", bonus_target_pct: "0",
  equity_per_year: "0", sign_on: "0", currency: "USD", location: null, work_arrangement: null,
  pto_days: null, start_date: null, deadline: null, notes: "",
};

// ---- money, in whole cents (BigInt), so the page never rounds a float ----

const MONEY = /^\d+(\.\d{1,2})?$/;

export function toCents(value: string): bigint {
  const text = value.trim();
  if (!MONEY.test(text)) throw new Error(`Not an amount: ${value}`);
  const [whole, fraction = ""] = text.split(".");
  return BigInt(whole) * 100n + BigInt(fraction.padEnd(2, "0"));
}

export function formatCents(cents: bigint): string {
  const sign = cents < 0n ? "-" : "";
  const abs = cents < 0n ? -cents : cents;
  const whole = (abs / 100n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${sign}${whole}.${(abs % 100n).toString().padStart(2, "0")}`;
}

/** base x pct / 100, half-up to the cent, as packages/career/offers.py does. */
export function bonusCents(base: string, pct: string): bigint {
  return (toCents(base) * toCents(pct) + 5_000n) / 10_000n;
}

export interface TotalLine {
  label: string;
  cents: bigint;
}

export interface Breakdown {
  parts: TotalLine[];
  steadyState: bigint;
  firstYear: bigint;
}

export function breakdown(offer: Pick<OfferIn, "base" | "bonus_target_pct" | "equity_per_year" | "sign_on">): Breakdown {
  const base = toCents(offer.base);
  const bonus = bonusCents(offer.base, offer.bonus_target_pct);
  const equity = toCents(offer.equity_per_year);
  const signOn = toCents(offer.sign_on);
  const steadyState = base + bonus + equity;
  return {
    parts: [
      { label: "base", cents: base },
      { label: `bonus ${trimPct(offer.bonus_target_pct)}%`, cents: bonus },
      { label: "equity / yr", cents: equity },
      { label: "sign-on (year 1)", cents: signOn },
    ],
    steadyState,
    firstYear: steadyState + signOn,
  };
}

function trimPct(pct: string): string {
  return pct.includes(".") ? pct.replace(/\.?0+$/, "") : pct;
}

/** "150,000.00 + 15,000.00 + 25,000.00 + 20,000.00 = 210,000.00" */
export function firstYearSum(b: Breakdown): string {
  return `${b.parts.map((p) => formatCents(p.cents)).join(" + ")} = ${formatCents(b.firstYear)}`;
}

export function steadyStateSum(b: Breakdown): string {
  const recurring = b.parts.slice(0, 3);
  return `${recurring.map((p) => formatCents(p.cents)).join(" + ")} = ${formatCents(b.steadyState)}`;
}

/** "3×4 + 2×5 = 22": weight × score for every criterion, 0 when unscored. */
export function matrixSum(criteria: Criterion[], scores: Record<string, number>): string {
  if (criteria.length === 0) return "no criteria yet";
  const terms = criteria.map((c) => `${c.weight}×${scores[c.name] ?? 0}`);
  const total = criteria.reduce((sum, c) => sum + c.weight * (scores[c.name] ?? 0), 0);
  return `${terms.join(" + ")} = ${total}`;
}

/** The error to show before sending, or null when the form can be saved. */
export function offerBlocker(offer: OfferIn): string | null {
  if (!offer.company.trim()) return "Add the company.";
  if (!offer.title.trim()) return "Add the title.";
  for (const [field, label] of [
    ["base", "Base"], ["bonus_target_pct", "Bonus %"], ["equity_per_year", "Equity"], ["sign_on", "Sign-on"],
  ] as const) {
    if (!MONEY.test(offer[field].trim())) return `${label} must be a number like 150000 or 12.5.`;
  }
  if (!/^[A-Z]{3}$/.test(offer.currency)) return "Currency is three capital letters, like USD.";
  return null;
}

// ---- fetchers -----------------------------------------------------------

export class OffersApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "OffersApiError";
    this.status = status;
  }
}

async function offersFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api/offers${path}`, { cache: "no-store", ...init });
  if (res.status === 204) return undefined as T;
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const message = typeof body?.error?.message === "string" ? body.error.message : "";
    throw new OffersApiError(message || `Request failed (${res.status})`, res.status);
  }
  return body as T;
}

function send(method: string, payload: unknown): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) };
}

export const offersApi = {
  list: () => offersFetch<OfferOut[]>(""),
  create: (offer: OfferIn) => offersFetch<OfferOut>("", send("POST", offer)),
  update: (id: string, offer: OfferIn) => offersFetch<OfferOut>(`/${id}`, send("PUT", offer)),
  remove: (id: string) => offersFetch<void>(`/${id}`, { method: "DELETE" }),
  criteria: () => offersFetch<Criterion[]>("/criteria"),
  saveCriteria: (criteria: Criterion[]) => offersFetch<Criterion[]>("/criteria", send("PUT", { criteria })),
  matrix: () => offersFetch<MatrixRow[]>("/matrix"),
  score: (id: string, scores: Record<string, number>) =>
    offersFetch<MatrixRow>(`/${id}/scores`, send("PUT", { scores })),
};
