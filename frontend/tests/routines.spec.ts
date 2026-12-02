import { test, expect, goTo, openWorkspace } from "./fixtures";
import { entry, mockTimeline, mockWatches } from "./mocks";
import {
  problemText,
  routineLabels,
  routineOf,
  statusWord,
} from "../lib/routines";
import type { Page } from "@playwright/test";

const navigation = (page: Page) =>
  page.getByRole("navigation", { name: "Workspace", exact: true });
const card = (page: Page, title: string) =>
  page
    .locator("li.routine")
    .filter({ has: page.getByRole("heading", { name: title, exact: true }) });

/** What a new account has: the Balanced level, with its own times and limits. */
const defaults = {
  proactivity: "balanced",
  tone: "brief",
  timezone: "America/Toronto",
  quiet_hours: { enabled: true, start: "22:00", end: "07:00" },
  weekdays_only: false,
  routines: {
    morning_brief: { enabled: true, time: "08:30" },
    closing_brief: { enabled: true },
    portfolio_check: {
      enabled: true,
      concentration_limit_percent: 35,
      report_changes: true,
    },
    cash_flow: { enabled: true, days_ahead: 7, starting_balance: 0 },
    weekly_review: { enabled: true, weekday: "friday", time: "17:00" },
    follow_up: { enabled: false, after_days: 2 },
  },
};
async function resetSettings(page: Page) {
  const response = await page.request.put("/api/companion/settings", {
    data: defaults,
  });
  expect(response.ok(), await response.text()).toBeTruthy();
}

test.describe("routine names and messages (no browser)", () => {
  test("every routine has a name for the feed", () => {
    expect(Object.keys(routineLabels).sort()).toEqual([
      "cash_flow",
      "closing_brief",
      "follow_up",
      "morning_brief",
      "portfolio_check",
      "weekly_review",
    ]);
    expect(routineOf({ routine: "weekly_review" })).toBe("weekly_review");
    expect(routineOf({ routine: "mystery" })).toBeUndefined();
    expect(routineOf({ routine: 7 })).toBeUndefined();
    expect(routineOf({})).toBeUndefined();
    expect(routineOf(undefined)).toBeUndefined();
  });

  test("a rejected update is explained in one plain sentence", () => {
    // A message from the server, as plain text.
    expect(
      problemText(
        "Unknown time zone 'Nowhere/Land'. Use an IANA name such as America/Toronto",
      ),
    ).toBe(
      "Unknown time zone 'Nowhere/Land'. Use an IANA name such as America/Toronto.",
    );
    // A list of problems, each with the field it is about.
    expect(
      problemText(
        JSON.stringify([
          {
            type: "string_pattern_mismatch",
            loc: ["body", "quiet_hours", "start"],
            msg: "String should match pattern",
          },
          {
            type: "value_error",
            loc: ["routines", "cash_flow", "days_ahead"],
            msg: "Input should be less than or equal to 90",
          },
        ]),
      ),
    ).toBe(
      "Quiet hours › start: String should match pattern. Routines › cash flow › days ahead: Input should be less than or equal to 90.",
    );
    expect(
      problemText(
        JSON.stringify([
          { loc: ["timezone"], msg: "Value error, Unknown time zone 'X'" },
        ]),
      ),
    ).toBe("Time zone: Unknown time zone 'X'.");
    // The "Value error," prefix is machinery, not something to read out.
    expect(
      problemText(
        JSON.stringify([
          {
            loc: [],
            msg: "Value error, Quiet hours must start and end at different times",
          },
        ]),
      ),
    ).toBe("Quiet hours must start and end at different times.");
    expect(problemText("HTTP 503: Service unavailable")).toBe(
      "HTTP 503: Service unavailable.",
    );
    expect(problemText("")).toBe("");
  });

  test("a run's outcome is always a word", () => {
    expect(statusWord).toEqual({
      posted: "Posted",
      nothing_to_report: "Nothing to report",
      could_not_run: "Could not run",
    });
  });
});

test.describe("proactive settings", () => {
  test.beforeEach(async ({ page }) => {
    await mockTimeline(page, []);
    await mockWatches(page, []);
    await resetSettings(page);
  });
  test.afterEach(async ({ page }) => {
    await resetSettings(page);
  });

  async function open(page: Page) {
    await page.goto("/#settings");
    await expect(
      page.getByRole("heading", { name: "How often I reach out" }),
    ).toBeVisible();
    await expect(page.getByRole("radio", { name: /^Balanced/ })).toBeChecked();
  }

  test("shows the level, and each routine with its schedule, last run and Run now", async ({
    page,
  }) => {
    await open(page);
    await expect(page.locator(".level-picker").getByRole("radio")).toHaveCount(
      4,
    );
    await expect(page.getByRole("radio", { name: /^Custom/ })).toBeDisabled();
    await expect(
      page.getByRole("radio", { name: "Brief", exact: true }),
    ).toBeChecked();
    const cards = page.locator("li.routine");
    await expect(cards).toHaveCount(6);
    await expect(cards.locator("h3")).toHaveText([
      "Morning brief",
      "Closing brief",
      "Portfolio check",
      "Cash flow",
      "Weekly review",
      "Follow-ups",
    ]);
    for (const title of [
      "Morning brief",
      "Closing brief",
      "Portfolio check",
      "Cash flow",
      "Weekly review",
      "Follow-ups",
    ]) {
      const c = card(page, title);
      await expect(c.getByRole("switch", { name: title })).toBeVisible();
      await expect(c.getByText("Schedule", { exact: true })).toBeVisible();
      await expect(c.getByText("Last run", { exact: true })).toBeVisible();
      await expect(c.getByRole("button", { name: /^Run now/ })).toBeEnabled();
    }
    // The schedule text is the server's own words, in the account's settings.
    await expect(card(page, "Morning brief")).toContainText(
      "Market days at 08:30",
    );
    await expect(card(page, "Weekly review")).toContainText("Fridays at 17:00");
    await expect(card(page, "Morning brief").getByRole("switch")).toBeChecked();
    await expect(
      card(page, "Follow-ups").getByRole("switch"),
    ).not.toBeChecked();
    // Off is said in words, not only by the switch.
    await expect(card(page, "Follow-ups")).toContainText("Off");
  });

  test("a level switches the routines it stands for", async ({ page }) => {
    await open(page);
    const save = page.waitForRequest(
      (r) =>
        r.url().endsWith("/api/companion/settings") && r.method() === "PUT",
    );
    await page.getByRole("radio", { name: /^Quiet/ }).click();
    expect((await save).postDataJSON()).toEqual({ proactivity: "quiet" });
    await expect(page.getByRole("radio", { name: /^Quiet/ })).toBeChecked();
    await expect(
      card(page, "Morning brief").getByRole("switch"),
    ).not.toBeChecked();
    await expect(
      card(page, "Portfolio check").getByRole("switch"),
    ).toBeChecked();
    await expect(page.getByText("Saved.").first()).toBeVisible();

    await page.getByRole("radio", { name: /^Engaged/ }).click();
    await expect(card(page, "Follow-ups").getByRole("switch")).toBeChecked();
    await expect(card(page, "Morning brief").getByRole("switch")).toBeChecked();
    // It is saved, not just shown.
    await page.reload();
    await expect(page.getByRole("radio", { name: /^Engaged/ })).toBeChecked();
  });

  test("changing one routine yourself makes the level Custom", async ({
    page,
  }) => {
    await open(page);
    const save = page.waitForRequest(
      (r) =>
        r.url().endsWith("/api/companion/settings") && r.method() === "PUT",
    );
    await card(page, "Morning brief").getByRole("switch").click();
    // Only that routine's switch is sent.
    expect((await save).postDataJSON()).toEqual({
      routines: { morning_brief: { enabled: false } },
    });
    await expect(page.getByRole("radio", { name: /^Custom/ })).toBeChecked();
    await expect(page.getByRole("radio", { name: /^Custom/ })).toBeEnabled();
    await expect(card(page, "Morning brief")).toContainText("Off");
    await expect(card(page, "Morning brief")).toContainText("Saved.");
    // Choosing a level again clears Custom.
    await page.getByRole("radio", { name: /^Balanced/ }).click();
    await expect(page.getByRole("radio", { name: /^Balanced/ })).toBeChecked();
    await expect(page.getByRole("radio", { name: /^Custom/ })).toBeDisabled();
  });

  test("a routine's own settings are saved and kept", async ({ page }) => {
    await open(page);
    const c = card(page, "Portfolio check");
    const save = c.getByRole("button", { name: /^Save portfolio check/ });
    await expect(save).toBeDisabled();
    await c.getByLabel("Concentration limit (%)").fill("40");
    await c.getByLabel("Also tell me when my holdings change").uncheck();
    const sent = page.waitForRequest(
      (r) =>
        r.url().endsWith("/api/companion/settings") && r.method() === "PUT",
    );
    await save.click();
    expect((await sent).postDataJSON()).toEqual({
      routines: {
        portfolio_check: {
          concentration_limit_percent: 40,
          report_changes: false,
        },
      },
    });
    await expect(c).toContainText("Saved.");
    // The server's schedule line follows the new limit.
    await expect(c).toContainText("passes 40%");
    await expect(save).toBeDisabled();
    await page.reload();
    await expect(
      card(page, "Portfolio check").getByLabel("Concentration limit (%)"),
    ).toHaveValue("40");
    await expect(
      card(page, "Portfolio check").getByLabel(
        "Also tell me when my holdings change",
      ),
    ).not.toBeChecked();

    const weekly = card(page, "Weekly review");
    await weekly.getByLabel("Day", { exact: true }).selectOption("monday");
    await weekly.getByLabel("Time of day").fill("09:15");
    await weekly.getByRole("button", { name: /^Save weekly review/ }).click();
    await expect(weekly).toContainText("Mondays at 09:15");
  });

  test("timing and quiet hours are saved", async ({ page }) => {
    await open(page);
    await page.getByLabel("Time zone").fill("Europe/London");
    await page.getByLabel("Quiet from").fill("23:30");
    await page.getByLabel("until", { exact: true }).fill("06:45");
    await page.getByLabel(/Weekdays only/).check();
    const sent = page.waitForRequest(
      (r) =>
        r.url().endsWith("/api/companion/settings") && r.method() === "PUT",
    );
    await page.getByRole("button", { name: "Save timing" }).click();
    expect((await sent).postDataJSON()).toEqual({
      timezone: "Europe/London",
      quiet_hours: { enabled: true, start: "23:30", end: "06:45" },
      weekdays_only: true,
    });
    await expect(page.getByText("Saved.").first()).toBeVisible();
    await page.reload();
    await expect(page.getByLabel("Time zone")).toHaveValue("Europe/London");
    await expect(page.getByLabel("Quiet from")).toHaveValue("23:30");
    await expect(page.getByLabel(/Weekdays only/)).toBeChecked();
    // With quiet hours off, their times cannot be edited.
    await page.getByLabel("Keep quiet hours").uncheck();
    await expect(page.getByLabel("Quiet from")).toBeDisabled();
    await expect(
      page.getByText(/Price alerts are market events/),
    ).toBeVisible();
  });

  test("a value the server rejects is explained, and nothing changes", async ({
    page,
  }) => {
    await open(page);
    await page.getByLabel("Time zone").fill("Nowhere/Land");
    await page.getByRole("button", { name: "Save timing" }).click();
    await expect(
      page.getByRole("alert").filter({ hasText: /Nowhere/ }),
    ).toHaveText(/Unknown time zone 'Nowhere\/Land'/);
    await page.reload();
    await expect(page.getByLabel("Time zone")).toHaveValue("America/Toronto");

    // Quiet hours that start and end together are refused with the reason.
    await page.getByLabel("Quiet from").fill("07:00");
    await page.getByRole("button", { name: "Save timing" }).click();
    await expect(
      page.getByRole("alert").filter({ hasText: /different times/ }),
    ).toBeVisible();

    // The weekly review on a weekend cannot sit beside weekdays only.
    const weekly = card(page, "Weekly review");
    await weekly.getByLabel("Day", { exact: true }).selectOption("saturday");
    await weekly.getByRole("button", { name: /^Save weekly review/ }).click();
    await expect(weekly).toContainText("Saved.");
    await page.getByLabel(/Weekdays only/).check();
    await page.getByLabel("Quiet from").fill("22:00");
    await page.getByRole("button", { name: "Save timing" }).click();
    await expect(
      page
        .getByRole("alert")
        .filter({ hasText: /weekly review is set for a weekend/i }),
    ).toBeVisible();
    await page.reload();
    await expect(page.getByLabel(/Weekdays only/)).not.toBeChecked();
  });

  test("unsaved timing edits survive an unrelated save", async ({ page }) => {
    await open(page);
    await page.getByLabel("Time zone").fill("Asia/Tokyo");
    await card(page, "Follow-ups").getByRole("switch").click();
    await expect(card(page, "Follow-ups")).toContainText("Saved.");
    await expect(page.getByLabel("Time zone")).toHaveValue("Asia/Tokyo");
  });

  test("the settings can be reached and used with the keyboard", async ({
    page,
  }) => {
    await open(page);
    const sw = card(page, "Closing brief").getByRole("switch");
    await sw.focus();
    await expect(sw).toBeFocused();
    expect(
      await sw.evaluate((el) => getComputedStyle(el).outlineStyle),
    ).not.toBe("none");
    await page.keyboard.press("Space");
    await expect(sw).not.toBeChecked();
    await expect(page.getByRole("radio", { name: /^Custom/ })).toBeChecked();
  });

  test("a failed load says so and can be retried", async ({ page }) => {
    let fail = true;
    await page.route("**/api/companion/settings", (route) =>
      fail && route.request().method() === "GET"
        ? route.fulfill({ status: 503, body: "Service unavailable" })
        : route.fallback(),
    );
    await page.goto("/#settings");
    await expect(
      page
        .getByRole("alert")
        .filter({ hasText: /couldn’t load these settings/ })
        .first(),
    ).toBeVisible();
    fail = false;
    await page.getByRole("button", { name: "Try again" }).first().click();
    await expect(page.getByRole("radio", { name: /^Balanced/ })).toBeChecked();
    await expect(page.locator("li.routine")).toHaveCount(6);
  });
});

test.describe("Run now", () => {
  test.beforeEach(async ({ page }) => {
    await mockTimeline(page, []);
    await mockWatches(page, []);
  });

  const run = (
    status: "posted" | "nothing_to_report" | "could_not_run",
    message: string,
    id: string,
  ) => ({
    routine: id,
    status,
    message,
    entry:
      status === "posted"
        ? {
            id: 99,
            key: "routine:" + id,
            role: "brief",
            content: message,
            meta: { routine: id },
            created_at: new Date().toISOString(),
          }
        : null,
  });

  test("says what happened, in words, for each kind of result", async ({
    page,
  }) => {
    const calls: string[] = [];
    await page.route("**/api/companion/routines/*/run", async (route) => {
      const id = route.request().url().split("/").at(-2)!;
      calls.push(id);
      await new Promise((r) => setTimeout(r, 400));
      const answers = {
        morning_brief: run("posted", "Posted the morning brief.", id),
        portfolio_check: run(
          "nothing_to_report",
          "No position is over your limit.",
          id,
        ),
        cash_flow: run(
          "could_not_run",
          "No cash-flow transactions recorded.",
          id,
        ),
      } as Record<string, ReturnType<typeof run>>;
      return route.fulfill({ json: answers[id] });
    });
    await page.goto("/#settings");
    const morning = card(page, "Morning brief");
    const button = morning.getByRole("button", { name: /^Run now/ });
    await button.click();
    // It cannot be started twice while it runs.
    await expect(
      morning.getByRole("button", { name: /^Running/ }),
    ).toBeDisabled();
    await expect(morning).toContainText("Posted.");
    await expect(morning).toContainText("Posted the morning brief.");
    await expect(button).toBeEnabled();

    const portfolio = card(page, "Portfolio check");
    await portfolio.getByRole("button", { name: /^Run now/ }).click();
    await expect(portfolio).toContainText("Nothing to report.");
    await expect(portfolio).toContainText("No position is over your limit.");
    await expect(
      portfolio.getByRole("button", { name: "Show on Today" }),
    ).toHaveCount(0);

    const cash = card(page, "Cash flow");
    await cash.getByRole("button", { name: /^Run now/ }).click();
    await expect(cash).toContainText("Could not run.");
    await expect(cash).toContainText("No cash-flow transactions recorded.");
    expect(calls).toEqual(["morning_brief", "portfolio_check", "cash_flow"]);

    // A run that posted can be followed to Today.
    await morning.getByRole("button", { name: "Show on Today" }).click();
    await expect(page).toHaveURL(/#today$/);
  });

  test("a run that fails to reach the server is reported", async ({ page }) => {
    await page.route("**/api/companion/routines/*/run", (route) =>
      route.fulfill({ status: 404, json: { detail: "Record not found" } }),
    );
    await page.goto("/#settings");
    const c = card(page, "Closing brief");
    await c.getByRole("button", { name: /^Run now/ }).click();
    await expect(c).toContainText("Record not found.");
  });

  test("works against the real server, and is remembered as the last run", async ({
    page,
  }) => {
    await page.goto("/#settings");
    const c = card(page, "Closing brief");
    await c.getByRole("button", { name: /^Run now/ }).click();
    await expect(c.locator(".routine-run p")).toContainText(
      /Posted\.|Nothing to report\.|Could not run\./,
      { timeout: 15000 },
    );
    await expect(c.getByText("Has not run yet")).toHaveCount(0);
    await expect(c.locator(".routine-facts")).toContainText(
      /Posted|Nothing to report|Could not run/,
    );
  });
});

test.describe("since you were last here, from the inbox", () => {
  const routineEntries = () => [
    entry(1, "user", "Hello", { job_id: "j0" }, "ask:a", 600),
    entry(2, "assistant", "Hi there.", { reply_to: "ask:a" }, "reply:a", 599),
    entry(
      3,
      "brief",
      "Morning brief — Wed\n\nYour recorded cash is 100.",
      { routine: "morning_brief" },
      "r3",
      40,
    ),
    entry(
      4,
      "watch",
      "Portfolio check: AMD is 41% of the portfolio.",
      { routine: "portfolio_check" },
      "r4",
      30,
    ),
    entry(
      5,
      "assistant",
      "A failed job has been waiting two days.",
      { routine: "follow_up" },
      "r5",
      20,
    ),
    entry(
      6,
      "watch",
      "**AMD** fell 3.4% from the previous close.",
      {},
      "w6",
      10,
    ),
  ];

  test("names routine posts after their routine, in the list and the feed", async ({
    page,
  }) => {
    await mockTimeline(page, routineEntries());
    await mockWatches(page, []);
    await openWorkspace(page);
    await expect(
      page.getByRole("heading", {
        level: 1,
        name: "4 updates since you were last here.",
      }),
    ).toBeVisible();
    const list = page.locator(".arrival-list button");
    await expect(list).toHaveCount(4);
    await expect(list.nth(0)).toContainText("Price alert");
    await expect(list.nth(1)).toContainText("Follow-up");
    await expect(list.nth(2)).toContainText("Portfolio check");
    await expect(list.nth(3)).toContainText("Morning brief");
    // A routine's post is not mistaken for a price alert, or for a reply.
    const kind = (id: number) => page.locator("#entry-" + id + " .card-kind");
    await expect(kind(3)).toHaveText("Morning brief");
    await expect(kind(4)).toHaveText("Portfolio check");
    await expect(kind(5)).toHaveText("Follow-up");
    await expect(kind(6)).toHaveText("Price alert");
    await expect(page.locator("#entry-4")).toHaveAttribute(
      "data-routine",
      "portfolio_check",
    );
    await expect(page.locator("#entry-6")).not.toHaveAttribute("data-routine");
    // An ordinary reply keeps its own name.
    await expect(page.locator("#entry-2")).toContainText("Hi there.");
  });

  test("the sidebar count and the marmot follow the inbox, then clear once Today was viewed", async ({
    page,
  }) => {
    const timeline = await mockTimeline(page, routineEntries());
    await mockWatches(page, []);
    await openWorkspace(page);
    await expect(
      navigation(page).getByRole("link", { name: /^Today\s*4\s*new/ }),
    ).toBeVisible();
    await expect(page.locator(".mascot-card")).toHaveAttribute(
      "data-reason",
      "alert",
    );
    await expect(page.locator(".mascot-status")).toHaveText(
      "4 new updates for you",
    );
    // Today stays on screen: everything it listed is marked seen, newest first.
    await expect
      .poll(() => timeline.seenCalls, { timeout: 12000 })
      .toEqual([6]);
    await expect(
      navigation(page).getByRole("link", { name: "Today", exact: true }),
    ).toBeVisible();
    await expect(page.locator(".mascot-card")).not.toHaveAttribute(
      "data-reason",
      "alert",
    );
    // The list stays for the rest of the visit, and is gone on the next.
    await expect(page.locator(".arrival-list button")).toHaveCount(4);
    await page.reload();
    await expect(
      page.getByRole("heading", { level: 1, name: "All quiet." }),
    ).toBeVisible();
    expect(timeline.seenCalls).toEqual([6]);
  });

  test("nothing is marked seen while Today is not the screen you are on", async ({
    page,
  }) => {
    const timeline = await mockTimeline(page, routineEntries());
    await mockWatches(page, []);
    await page.goto("/#tools");
    await expect(
      navigation(page).getByRole("link", { name: /^Today\s*4\s*new/ }),
    ).toBeVisible();
    await page.waitForTimeout(6500);
    expect(timeline.seenCalls).toEqual([]);
    await expect(
      navigation(page).getByRole("link", { name: /^Today\s*4\s*new/ }),
    ).toBeVisible();
    await goTo(page, "Today");
    await expect
      .poll(() => timeline.seenCalls, { timeout: 12000 })
      .toEqual([6]);
  });

  test("counts what the inbox cannot list, and says so", async ({ page }) => {
    await mockTimeline(page, routineEntries());
    await mockWatches(page, []);
    const all = routineEntries().slice(2).reverse();
    await page.route("**/api/companion/inbox", (route) =>
      route.fulfill({
        json: { unseen_count: 9, last_seen_id: 1, entries: all },
      }),
    );
    await openWorkspace(page);
    await expect(
      page.getByRole("heading", {
        level: 1,
        name: "9 updates since you were last here.",
      }),
    ).toBeVisible();
    await expect(page.locator(".arrival-list button")).toHaveCount(4);
    await expect(
      page.getByText("and 5 earlier in the activity below."),
    ).toBeVisible();
    await expect(
      navigation(page).getByRole("link", { name: /^Today\s*9\s*new/ }),
    ).toBeVisible();
  });

  test("a catch-up reply moves the marker through what it covered", async ({
    page,
  }) => {
    const timeline = await mockTimeline(page, [
      entry(1, "brief", "Old brief", { routine: "morning_brief" }, "r1", 90),
      entry(2, "watch", "Old alert", {}, "w2", 80),
      entry(
        3,
        "assistant",
        "Recap of the first two.",
        { catch_up_through: 2 },
        "c3",
        70,
      ),
      entry(4, "watch", "A fresh alert.", {}, "w4", 5),
    ]);
    await mockWatches(page, []);
    await openWorkspace(page);
    await expect(
      page.getByRole("heading", {
        level: 1,
        name: "1 update since you were last here.",
      }),
    ).toBeVisible();
    await expect.poll(() => timeline.seenCalls[0]).toBe(2);
  });

  test("an inbox that cannot be read leaves Today working", async ({
    page,
  }) => {
    await mockTimeline(page, routineEntries().slice(0, 2));
    await mockWatches(page, []);
    await page.route("**/api/companion/inbox", (route) =>
      route.fulfill({ status: 500, body: "Internal Server Error" }),
    );
    await openWorkspace(page);
    await expect(
      page.getByRole("heading", { level: 1, name: "All quiet." }),
    ).toBeVisible();
    await expect(page.locator("#entry-2")).toContainText("Hi there.");
    await expect(
      navigation(page).getByRole("link", { name: "Today", exact: true }),
    ).toBeVisible();
  });

  test("a routine post that arrives on another screen raises the notice with its name", async ({
    page,
  }) => {
    test.setTimeout(60000);
    const timeline = await mockTimeline(page, routineEntries().slice(0, 2));
    await mockWatches(page, []);
    await page.goto("/#settings");
    await expect(
      page.getByRole("heading", { name: "How often I reach out" }),
    ).toBeVisible();
    timeline.entries.push(
      entry(
        7,
        "assistant",
        "A paper account has been paused for three days.",
        { routine: "follow_up" },
        "r7",
        0,
      ),
    );
    const notice = page.locator(".arrival-notice");
    await expect(notice).toBeVisible({ timeout: 15000 });
    // Not "Reply ready": it is the marmot reaching out, and says which routine.
    await expect(notice).toContainText("Follow-up");
    await expect(notice).not.toContainText("Reply ready");
    await expect(
      navigation(page).getByRole("link", { name: /^Today\s*1\s*new/ }),
    ).toBeVisible({ timeout: 25000 });
  });
});
