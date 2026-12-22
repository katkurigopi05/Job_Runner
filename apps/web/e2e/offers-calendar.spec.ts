import { test as base, expect, type APIRequestContext } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;
const SECRET = "https://calendar.example/private-abc123def/basic.ics";

const test = base.extend<{ runtimeErrors: string[] }>({
  runtimeErrors: [
    async ({ page }, use) => {
      const errors: string[] = [];
      page.on("pageerror", (error) => errors.push(error.message));
      page.on("console", (message) => {
        if (message.type() === "error") errors.push(message.text());
      });
      await use(errors);
      expect(errors, "browser runtime/console errors").toEqual([]);
    },
    { auto: true },
  ],
});

async function callsTo(request: APIRequestContext, prefix: string) {
  const calls = (await (await request.get(`${apiOrigin}/__calls`)).json()) as {
    method: string;
    path: string;
    body: Record<string, unknown> | null;
  }[];
  return calls.filter((call) => call.path.startsWith(prefix));
}

test.beforeEach(async ({ request }) => {
  await request.post(`${apiOrigin}/__reset`);
  await request.post(`${apiOrigin}/__table-fixtures`);
});

test("offers: add two, see the arithmetic, score the matrix", async ({ page, request }) => {
  await page.goto("/offers");
  await expect(page.getByRole("link", { name: "Offers" })).toHaveAttribute("aria-current", "page");

  const form = page.getByRole("form", { name: "Add an offer" });
  await form.getByRole("button", { name: "Add offer" }).click();
  await expect(form.getByRole("alert")).toHaveText("Add the company.");

  await form.getByLabel("Company").fill("Acme");
  await form.getByLabel("Title").fill("Engineer");
  await form.getByLabel("Base salary / yr").fill("150000");
  await form.getByLabel("Bonus target %").fill("10");
  await form.getByLabel("Equity / yr").fill("25000");
  await form.getByLabel("Sign-on").fill("20000");
  await form.getByLabel("Decision deadline (PT)").fill("2027-01-15");
  await form.getByRole("button", { name: "Add offer" }).click();

  await expect(page.getByTestId("first-year-Acme")).toHaveText("USD 210,000.00");
  await expect(page.getByText("150,000.00 + 15,000.00 + 25,000.00 + 20,000.00 = 210,000.00")).toBeVisible();
  await expect(page.getByText("150,000.00 + 15,000.00 + 25,000.00 = 190,000.00")).toBeVisible();

  await form.getByLabel("Company").fill("Globex");
  await form.getByLabel("Title").fill("Senior Engineer");
  await form.getByLabel("Base salary / yr").fill("160000");
  await form.getByRole("button", { name: "Add offer" }).click();
  await expect(page.getByTestId("first-year-Globex")).toHaveText("USD 160,000.00");

  await page.getByRole("button", { name: "Save criteria" }).click();
  await page.getByLabel("Acme pay score").selectOption("4");
  await page.getByLabel("Acme team score").selectOption("5");
  await expect(page.getByTestId("matrix-Acme")).toHaveText("3×4 + 3×0 + 2×0 + 2×5 = 22");
  await expect(page.getByTestId("matrix-Globex")).toHaveText("3×0 + 3×0 + 2×0 + 2×0 = 0");

  const posted = (await callsTo(request, "/offers")).filter((c) => c.method === "POST");
  expect(posted.map((c) => c.body?.company)).toEqual(["Acme", "Globex"]);
  expect(posted[0].body).not.toHaveProperty("first_year_total");
});

test("tracker: Upcoming shows PT across the DST change and links on confirm", async ({ page, request }) => {
  await page.goto("/tracker");
  const panel = page.getByRole("region", { name: "Upcoming", exact: true });
  await expect(panel.getByText("No calendar events in the next 60 days")).toBeVisible();
  await expect(page.getByRole("link", { name: "Upcoming" })).toHaveAttribute("href", "/tracker#calendar-upcoming");

  await panel.getByText("Calendar source").click();
  await panel.getByLabel("Calendar file (.ics)").setInputFiles({
    name: "work.ics", mimeType: "text/calendar", buffer: Buffer.from("BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n"),
  });
  await panel.getByRole("button", { name: "Upload .ics" }).click();
  await expect(panel.getByText("4 events read.")).toBeVisible();

  await expect(panel.getByText("Sat, Mar 13 · 10:00 AM PST")).toBeVisible();
  await expect(panel.getByText("Sun, Mar 14 · 10:00 AM PDT")).toBeVisible();
  await expect(panel.getByText("Sat, Mar 20 · all day")).toBeVisible();

  const interview = panel.getByRole("listitem").filter({ hasText: "Interview with Acme" });
  await expect(interview.getByText("Interview for an open application?")).toBeVisible();
  await interview.getByRole("button", { name: "Link it" }).click();
  await expect(interview.getByRole("link", { name: "linked application" })).toHaveAttribute(
    "href", "/applications/synthetic-application",
  );
  const links = (await callsTo(request, "/calendar/events/")).filter((c) => c.method === "PUT");
  expect(links.map((c) => c.body)).toEqual([{ application_id: "synthetic-application" }]);
});

test("tracker: the private address is sent once and never shown", async ({ page, request }) => {
  await page.goto("/tracker");
  const panel = page.getByRole("region", { name: "Upcoming", exact: true });
  await panel.getByText("Calendar source").click();
  const address = panel.getByLabel("Private iCal address");
  await expect(address).toHaveAttribute("type", "password");
  await address.fill(SECRET);
  await panel.getByRole("button", { name: "Save address" }).click();

  await expect(panel.getByText("Address saved. It is kept in the vault and not shown again.")).toBeVisible();
  await expect(panel.getByText("Private address set")).toBeVisible();
  await expect(panel.getByLabel("Private iCal address")).toHaveCount(0);
  expect(await page.content()).not.toContain("abc123def");

  await panel.getByRole("button", { name: "Refresh" }).click();
  await expect(panel.getByText(/Private address set, read /)).toBeVisible();
  const calendarCalls = await callsTo(request, "/calendar");
  const puts = calendarCalls.filter((c) => c.method === "PUT" && c.path === "/calendar/source");
  expect(puts.map((c) => c.body)).toEqual([{ url: SECRET }]);
  expect(calendarCalls.some((c) => c.method === "POST" && c.path === "/calendar/refresh")).toBe(true);
});
