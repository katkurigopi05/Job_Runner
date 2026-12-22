// Deterministic mock of the Wave 5 offers and calendar API.
//   /offers, /offers/{id}, /offers/criteria, /offers/matrix, /offers/{id}/scores
//   /calendar/events, /calendar/source, /calendar/upload, /calendar/refresh,
//   /calendar/events/{id}/link
// Totals use whole cents, as packages/career/offers.py does with Decimal.

const cents = (value) => {
  const [whole, fraction = ""] = String(value).split(".");
  return BigInt(whole) * 100n + BigInt(fraction.padEnd(2, "0").slice(0, 2));
};
const money = (c) => `${c / 100n}.${(c % 100n).toString().padStart(2, "0")}`;

function withTotals(offer) {
  const base = cents(offer.base);
  const bonus = (base * cents(offer.bonus_target_pct) + 5000n) / 10000n;
  const steady = base + bonus + cents(offer.equity_per_year);
  return { ...offer, steady_state_total: money(steady), first_year_total: money(steady + cents(offer.sign_on)) };
}

// Weekly 10:00 PT standup across 2027-03-14 (PST, then PDT), an all-day event,
// and an interview whose title names the open application's company.
const UPLOADED = [
  { id: "ev-std-1", uid: "std", summary: "Standup", location: null, starts_at: "2027-03-13T18:00:00Z",
    ends_at: null, all_day: false, all_day_date: null, application_id: null, suggested_application_id: null },
  { id: "ev-std-2", uid: "std", summary: "Standup", location: null, starts_at: "2027-03-14T17:00:00Z",
    ends_at: null, all_day: false, all_day_date: null, application_id: null, suggested_application_id: null },
  { id: "ev-int", uid: "int", summary: "Interview with Acme", location: "Zoom", starts_at: "2027-03-16T17:00:00Z",
    ends_at: "2027-03-16T18:00:00Z", all_day: false, all_day_date: null, application_id: null,
    suggested_application_id: "synthetic-application" },
  { id: "ev-day", uid: "day", summary: "Offsite", location: null, starts_at: "2027-03-20T07:00:00Z",
    ends_at: "2027-03-21T07:00:00Z", all_day: true, all_day_date: "2027-03-20", application_id: null,
    suggested_application_id: null },
];

export function createCareerHandler(now) {
  let offers = [];
  let criteria = [];
  let seq = 0;
  let events = [];
  let source = { configured: false, last_refreshed_at: null, last_error: null };

  function reset() {
    offers = []; criteria = []; seq = 0; events = [];
    source = { configured: false, last_refreshed_at: null, last_error: null };
  }

  function matrixRow(offer) {
    const scores = Object.fromEntries(Object.entries(offer.scores ?? {}).filter(([name]) => criteria.some((c) => c.name === name)));
    const total = criteria.reduce((sum, c) => sum + c.weight * (scores[c.name] ?? 0), 0);
    return { offer_id: offer.id, weighted_total: total, scores };
  }

  const publicOffer = (offer) => Object.fromEntries(Object.entries(offer).filter(([key]) => key !== "scores"));

  function handleOffers(method, path, body, json) {
    if (path === "/offers/criteria") {
      if (method === "PUT") criteria = body.criteria;
      return json(criteria);
    }
    if (path === "/offers/matrix") return json(offers.map(matrixRow));
    if (path === "/offers" && method === "GET") return json(offers.map(publicOffer));
    if (path === "/offers" && method === "POST") {
      seq += 1;
      const offer = withTotals({ ...body, id: `offer-${seq}`, scores: {}, created_at: now, updated_at: now });
      offers = [...offers, offer];
      return json(publicOffer(offer), 201);
    }
    const scored = path.match(/^\/offers\/([^/]+)\/scores$/);
    if (scored && method === "PUT") {
      offers = offers.map((o) => (o.id === scored[1] ? { ...o, scores: body.scores } : o));
      return json(matrixRow(offers.find((o) => o.id === scored[1])));
    }
    const one = path.match(/^\/offers\/([^/]+)$/);
    if (one && method === "PUT") {
      offers = offers.map((o) => (o.id === one[1] ? withTotals({ ...o, ...body }) : o));
      return json(publicOffer(offers.find((o) => o.id === one[1])));
    }
    if (one && method === "DELETE") {
      offers = offers.filter((o) => o.id !== one[1]);
      return json(null, 204);
    }
    return false;
  }

  function handleCalendar(method, path, body, json) {
    if (path === "/calendar/events") return json(events);
    if (path === "/calendar/source" && method === "GET") return json(source);
    if (path === "/calendar/source" && method === "PUT") {
      source = { configured: true, last_refreshed_at: null, last_error: null };
      return json(source);
    }
    if (path === "/calendar/source" && method === "DELETE") {
      source = { configured: false, last_refreshed_at: null, last_error: null };
      return json(source);
    }
    if (path === "/calendar/refresh") {
      source = { ...source, last_refreshed_at: now };
      return json(source);
    }
    if (path === "/calendar/upload") {
      events = UPLOADED;
      return json({ stored: events.length });
    }
    const linked = path.match(/^\/calendar\/events\/([^/]+)\/link$/);
    if (linked && method === "PUT") {
      events = events.map((e) => (e.id === linked[1]
        ? { ...e, application_id: body.application_id, suggested_application_id: body.application_id ? null : e.suggested_application_id }
        : e));
      return json(events.find((e) => e.id === linked[1]));
    }
    return false;
  }

  return {
    reset,
    handle(req, url, body, json) {
      const path = url.pathname;
      if (path.startsWith("/offers")) return handleOffers(req.method, path, body, json) !== false;
      if (path.startsWith("/calendar")) return handleCalendar(req.method, path, body, json) !== false;
      return false;
    },
  };
}
