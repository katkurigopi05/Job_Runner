// Unit tests for career-insights helpers: small-sample counts vs percents,
// minimum trend points, series grouping, formatting, and API fetchers.
import assert from "node:assert/strict";
import { afterEach, describe, test } from "node:test";

import {
  CareerInsightsApiError,
  MIN_TREND_POINTS,
  SMALL_SAMPLE,
  fetchConversion,
  fetchSalaryTrends,
  fetchSkillTrends,
  formatConversionCell,
  formatMedianDays,
  formatShortSalary,
  formatYearlySalary,
  groupSalaryByRole,
  groupSkillsByName,
  hasEnoughTrendPoints,
  isSmallSample,
  salaryMidpoint,
} from "../src/lib/career-insights.ts";

describe("small sample formatting", () => {
  test("constants match packages/career/contracts.py", () => {
    assert.equal(SMALL_SAMPLE, 5);
    assert.equal(MIN_TREND_POINTS, 3);
  });

  test("formats counts as 'X of Y' when small_sample is true or submitted < 5", () => {
    const small = { submitted: 4, small_sample: true };
    assert.equal(isSmallSample(small), true);
    assert.equal(formatConversionCell(3, small), "3 of 4");
    assert.equal(formatConversionCell(0, small), "0 of 4");

    // Defensive: never emit a percentage below SMALL_SAMPLE even if flag is false.
    const unflaggedSmall = { submitted: 4, small_sample: false };
    assert.equal(isSmallSample(unflaggedSmall), true);
    assert.equal(formatConversionCell(3, unflaggedSmall), "3 of 4");

    // Zero submitted stays a count and never produces NaN%.
    assert.equal(formatConversionCell(0, { submitted: 0, small_sample: false }), "0 of 0");
  });

  test("formats a percent when submitted >= 5 and small_sample is false", () => {
    const large = { submitted: 8, small_sample: false };
    assert.equal(isSmallSample(large), false);
    assert.equal(formatConversionCell(6, large), "75%");
    assert.equal(formatConversionCell(3, { submitted: 5, small_sample: false }), "60%");
    assert.equal(formatConversionCell(0, large), "0%");
  });

  test("still respects small_sample=true even when submitted >= 5", () => {
    const flagged = { submitted: 6, small_sample: true };
    assert.equal(isSmallSample(flagged), true);
    assert.equal(formatConversionCell(3, flagged), "3 of 6");
  });

  test("formats median days cleanly", () => {
    assert.equal(formatMedianDays(null), "—");
    assert.equal(formatMedianDays(1), "1 day");
    assert.equal(formatMedianDays(4.5), "4.5 days");
    assert.equal(formatMedianDays(0), "0 days");
  });
});

describe("trend points and series grouping", () => {
  test("requires at least MIN_TREND_POINTS (3) to draw a line", () => {
    assert.equal(hasEnoughTrendPoints([]), false);
    assert.equal(hasEnoughTrendPoints([1]), false);
    assert.equal(hasEnoughTrendPoints([1, 2]), false);
    assert.equal(hasEnoughTrendPoints([1, 2, 3]), true);
  });

  test("computes salary midpoints and groups by role family in chronological order", () => {
    assert.equal(salaryMidpoint({
      role_family: "backend", month: "2026-01", postings: 2,
      median_min_yearly: 150000, median_max_yearly: 190000,
    }), 170000);
    assert.equal(salaryMidpoint({
      role_family: "backend", month: "2026-01", postings: 2,
      median_min_yearly: 150000, median_max_yearly: null,
    }), 150000);
    assert.equal(salaryMidpoint({
      role_family: "backend", month: "2026-01", postings: 2,
      median_min_yearly: null, median_max_yearly: null,
    }), null);

    const series = groupSalaryByRole([
      { role_family: "ml", month: "2026-02", postings: 4, median_min_yearly: 180000, median_max_yearly: 220000 },
      { role_family: "backend", month: "2026-03", postings: 5, median_min_yearly: 155000, median_max_yearly: 195000 },
      { role_family: "backend", month: "2026-01", postings: 3, median_min_yearly: 145000, median_max_yearly: 185000 },
      { role_family: "backend", month: "2026-02", postings: 4, median_min_yearly: 150000, median_max_yearly: 190000 },
      { role_family: "ml", month: "2026-01", postings: 3, median_min_yearly: 175000, median_max_yearly: 215000 },
    ]);

    assert.deepEqual(series.map((s) => s.role_family), ["backend", "ml"]);
    assert.equal(series[0].canDrawLine, true);
    assert.deepEqual(series[0].points.map((p) => p.month), ["2026-01", "2026-02", "2026-03"]);
    assert.equal(series[0].totalPostings, 12);
    assert.equal(series[1].canDrawLine, false);
    assert.equal(series[1].points.length, 2);
  });

  test("groups skills by name, sorts weeks chronologically, and preserves resume backing", () => {
    const series = groupSkillsByName([
      { skill: "Kubernetes", week: "2026-01-12", postings: 14, backed_by_base_resume: false },
      { skill: "Python", week: "2026-01-19", postings: 20, backed_by_base_resume: true },
      { skill: "Python", week: "2026-01-05", postings: 18, backed_by_base_resume: true },
      { skill: "Python", week: "2026-01-12", postings: 19, backed_by_base_resume: true },
      { skill: "Kubernetes", week: "2026-01-05", postings: 12, backed_by_base_resume: false },
    ]);

    assert.deepEqual(series.map((s) => s.skill), ["Python", "Kubernetes"]);
    assert.equal(series[0].backed_by_base_resume, true);
    assert.equal(series[0].canDrawLine, true);
    assert.deepEqual(series[0].points.map((p) => p.week), ["2026-01-05", "2026-01-12", "2026-01-19"]);
    assert.equal(series[1].backed_by_base_resume, false);
    assert.equal(series[1].canDrawLine, false);
  });

  test("formats yearly and compact salaries", () => {
    assert.equal(formatYearlySalary(null), "—");
    assert.equal(formatYearlySalary(165000), "$165,000");
    assert.equal(formatShortSalary(165000), "$165k");
    assert.equal(formatShortSalary(800), "$800");
  });
});

describe("fetchers", () => {
  const realFetch = globalThis.fetch;
  afterEach(() => { globalThis.fetch = realFetch; });

  test("requests the expected analytics endpoints", async () => {
    const asked = [];
    globalThis.fetch = async (url) => {
      asked.push(url);
      if (String(url).includes("/conversion")) return Response.json({ by: "company", rows: [] });
      return Response.json([]);
    };

    assert.deepEqual(await fetchConversion("company"), { by: "company", rows: [] });
    assert.deepEqual(await fetchSalaryTrends(), []);
    assert.deepEqual(await fetchSkillTrends(), []);
    assert.deepEqual(asked, [
      "/api/analytics/conversion?by=company",
      "/api/analytics/trends/salary",
      "/api/analytics/trends/skills",
    ]);
  });

  test("surfaces error envelope code and message", async () => {
    globalThis.fetch = async () => Response.json(
      { error: { code: "analytics_failed", message: "Database is offline" } },
      { status: 503 },
    );
    await assert.rejects(
      fetchConversion("source"),
      (err) =>
        err instanceof CareerInsightsApiError &&
        err.status === 503 &&
        err.code === "analytics_failed" &&
        err.message === "Database is offline",
    );
  });

  test("falls back to status text when response is not the envelope", async () => {
    globalThis.fetch = async () => new Response("Bad Gateway", { status: 502 });
    await assert.rejects(fetchSalaryTrends(), /Request failed \(502\)/);
  });
});
