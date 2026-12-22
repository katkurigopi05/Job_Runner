// Unit tests for the /offers arithmetic and the Pacific Time calendar display.
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  bonusCents,
  breakdown,
  EMPTY_OFFER,
  firstYearSum,
  formatCents,
  matrixSum,
  offerBlocker,
  steadyStateSum,
  toCents,
} from "../src/lib/offers.ts";
import { eventWhen, formatAllDay, formatPt, icsBlocker, ptZoneName } from "../src/lib/calendar.ts";

const ACME = { base: "150000", bonus_target_pct: "10", equity_per_year: "25000.00", sign_on: "20000" };

describe("offer arithmetic", () => {
  test("totals match the API's Decimal sums", () => {
    const b = breakdown(ACME);
    assert.equal(formatCents(b.steadyState), "190,000.00");
    assert.equal(formatCents(b.firstYear), "210,000.00");
    assert.equal(firstYearSum(b), "150,000.00 + 15,000.00 + 25,000.00 + 20,000.00 = 210,000.00");
    assert.equal(steadyStateSum(b), "150,000.00 + 15,000.00 + 25,000.00 = 190,000.00");
    assert.equal(b.parts[1].label, "bonus 10%");
  });

  test("bonus rounds half-up to the cent like the server", () => {
    // 123456.78 × 7.5% = 9259.2585 → 9259.26
    assert.equal(bonusCents("123456.78", "7.5"), 925926n);
    assert.equal(breakdown({ ...ACME, bonus_target_pct: "7.50" }).parts[1].label, "bonus 7.5%");
  });

  test("amounts parse exactly and refuse junk", () => {
    assert.equal(toCents("0.1"), 10n);
    assert.equal(toCents("12.34"), 1234n);
    assert.throws(() => toCents("1e5"));
    assert.throws(() => toCents("-5"));
  });

  test("matrix shows weight × score", () => {
    const criteria = [{ name: "pay", weight: 3 }, { name: "team", weight: 2 }];
    assert.equal(matrixSum(criteria, { pay: 4, team: 5 }), "3×4 + 2×5 = 22");
    assert.equal(matrixSum(criteria, { pay: 4 }), "3×4 + 2×0 = 12");
    assert.equal(matrixSum([], {}), "no criteria yet");
  });

  test("form blocker names the first problem", () => {
    assert.equal(offerBlocker(EMPTY_OFFER), "Add the company.");
    const ok = { ...EMPTY_OFFER, company: "Acme", title: "Engineer", base: "150000" };
    assert.equal(offerBlocker(ok), null);
    assert.match(offerBlocker({ ...ok, base: "lots" }), /Base/);
    assert.match(offerBlocker({ ...ok, currency: "usd" }), /Currency/);
  });
});

describe("calendar in Pacific Time", () => {
  test("weekly 10:00 stays 10:00 across 2027-03-14, labelled PST then PDT", () => {
    assert.equal(formatPt("2027-03-13T18:00:00Z"), "Sat, Mar 13 · 10:00 AM PST");
    assert.equal(formatPt("2027-03-14T17:00:00Z"), "Sun, Mar 14 · 10:00 AM PDT");
    assert.equal(ptZoneName("2027-03-14T17:00:00Z"), "PDT");
  });

  test("and across 2027-11-07, PDT then PST", () => {
    assert.equal(formatPt("2027-11-06T17:00:00Z"), "Sat, Nov 6 · 10:00 AM PDT");
    assert.equal(formatPt("2027-11-07T18:00:00Z"), "Sun, Nov 7 · 10:00 AM PST");
  });

  test("an all-day event shows its PT date, never the day before", () => {
    assert.equal(formatAllDay("2027-03-20"), "Sat, Mar 20 · all day");
    const event = {
      id: "1", uid: "a", summary: "Offsite", location: null, starts_at: "2027-03-20T07:00:00Z",
      ends_at: null, all_day: true, all_day_date: "2027-03-20", application_id: null,
      suggested_application_id: null,
    };
    assert.equal(eventWhen(event), "Sat, Mar 20 · all day");
    assert.equal(eventWhen({ ...event, all_day: false, all_day_date: null }), "Sat, Mar 20 · 12:00 AM PDT");
  });

  test("upload blocker", () => {
    assert.equal(icsBlocker(null), "Choose an .ics file.");
    assert.equal(icsBlocker({ name: "cal.txt", size: 10 }), "That is not an .ics file.");
    assert.match(icsBlocker({ name: "cal.ics", size: 3 * 1024 * 1024 }), /2 MB/);
    assert.equal(icsBlocker({ name: "Cal.ICS", size: 10 }), null);
  });
});
