import { test, expect, openWorkspace, openAction, goTo } from "./fixtures";
import { tools } from "../lib/research-tools";
import {
  entry,
  mockRunningJob,
  mockTimeline,
  mockWatches,
  runningChatJob,
} from "./mocks";

const navigation = (page: import("@playwright/test").Page) =>
  page.getByRole("navigation", { name: "Workspace", exact: true });

const settledTimeline = () => [
  entry(1, "user", "What is my recorded cash?", { job_id: "j0" }, "ask:a", 600),
  entry(
    2,
    "assistant",
    "Your recorded cash is 100.",
    { reply_to: "ask:a" },
    "reply:a",
    599,
  ),
];

test.describe("sidebar and addresses", () => {
  test("five entries, the current one marked, each at its own address", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await mockTimeline(page, []);
    await page.goto("/#assistant");
    const nav = navigation(page);
    await expect(nav.getByRole("link")).toHaveText([
      /^Today/,
      /^Bot/,
      /^Portfolio/,
      /^Tools/,
      /^Settings/,
    ]);
    const link = (name: string) =>
      nav.getByRole("link", { name: new RegExp("^" + name) });
    // #assistant still opens the surface that holds the conversation.
    await expect(link("Today")).toHaveAttribute("aria-current", "page");
    await expect(page).toHaveURL(/#assistant$/);
    await expect(page.getByLabel("Message Quantara")).toBeVisible();

    await link("Bot").click();
    await expect(page).toHaveURL(/#bot$/);
    await expect(link("Bot")).toHaveAttribute("aria-current", "page");
    await expect(link("Today")).not.toHaveAttribute("aria-current", "page");
    await expect(page.getByRole("heading", { level: 1 })).toBeFocused();

    await link("Portfolio").click();
    await expect(page).toHaveURL(/#portfolio$/);
    await expect(link("Portfolio")).toHaveAttribute("aria-current", "page");
    await expect(link("Today")).not.toHaveAttribute("aria-current", "page");
    await expect(page.getByRole("heading", { level: 1 })).toBeFocused();

    await link("Tools").click();
    await expect(page).toHaveURL(/#tools$/);
    await expect(page.getByRole("heading", { name: "Tools" })).toBeFocused();

    await link("Settings").click();
    await expect(page).toHaveURL(/#settings$/);
    await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();

    // The back button walks back through every screen.
    await page.goBack();
    await expect(link("Tools")).toHaveAttribute("aria-current", "page");
    await page.goBack();
    await expect(link("Portfolio")).toHaveAttribute("aria-current", "page");
    await page.goBack();
    await expect(link("Bot")).toHaveAttribute("aria-current", "page");
    await page.goBack();
    await expect(link("Today")).toHaveAttribute("aria-current", "page");
    await page.goForward();
    await expect(link("Bot")).toHaveAttribute("aria-current", "page");
  });

  test("addresses typed or followed from elsewhere open the right place", async ({
    page,
  }) => {
    await mockTimeline(page, []);
    await page.goto("/#tools/backtest");
    await expect(
      page.getByRole("region", { name: "Run a backtest", exact: true }),
    ).toBeVisible();
    await expect(
      navigation(page).getByRole("link", { name: /^Tools/ }),
    ).toHaveAttribute("aria-current", "page");
    // A link from another page only changes the hash; the app follows it.
    await page.evaluate(() => (window.location.hash = "#settings"));
    await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();
    await page.evaluate(() => (window.location.hash = "#nowhere"));
    await expect(
      page.getByRole("region", { name: "Conversation" }),
    ).toBeVisible();
    await page.reload();
    await expect(
      page.getByRole("region", { name: "Conversation" }),
    ).toBeVisible();
  });

  test("keyboard users can skip the navigation and reach every entry", async ({
    page,
  }) => {
    await mockTimeline(page, []);
    await openWorkspace(page);
    await page.keyboard.press("Tab");
    const skip = page.getByRole("link", { name: "Skip to content" });
    await expect(skip).toBeFocused();
    await expect(skip).toBeInViewport();
    await page.keyboard.press("Enter");
    await expect(page.locator("main#workspace-content")).toBeFocused();
    const nav = navigation(page);
    for (const name of ["Today", "Bot", "Portfolio", "Tools", "Settings"]) {
      const link = nav.getByRole("link", { name: new RegExp("^" + name) });
      await link.focus();
      await expect(link).toBeFocused();
      // A visible focus ring, not just a focused element.
      expect(
        await link.evaluate((el) => getComputedStyle(el).outlineStyle),
      ).not.toBe("none");
    }
  });
});

const chips = (page: import("@playwright/test").Page) =>
  page.getByRole("list", { name: "Suggestions" });
const openMarmotMenu = async (page: import("@playwright/test").Page) => {
  await page.getByRole("button", { name: /Quantara.s marmot/ }).click();
  return page.getByRole("menu", { name: "What I can do" });
};

test.describe("Today greeting and what arrived", () => {
  test("says plainly that nothing is new when nothing is", async ({ page }) => {
    await mockTimeline(page, settledTimeline());
    await mockWatches(page, []);
    await openWorkspace(page);
    await expect(
      page.getByRole("heading", { level: 1, name: "All quiet." }),
    ).toBeVisible();
    await expect(page.locator(".new-marker")).toHaveCount(0);
    await expect(
      navigation(page).getByRole("link", { name: "Today", exact: true }),
    ).toBeVisible();
    await expect(page.locator(".mascot-card")).not.toHaveAttribute(
      "data-reason",
      "alert",
    );
    // The earlier exchange is still in the thread.
    await expect(page.locator("#entry-2")).toContainText(
      "Your recorded cash is 100.",
    );
  });

  test("marks what arrived in the thread, counts it, and remembers it was seen", async ({
    page,
  }) => {
    const timeline = await mockTimeline(page, [
      ...settledTimeline(),
      entry(
        3,
        "watch",
        "**AMD** fell 3.4% from the previous close.",
        {},
        "w3",
        42,
      ),
      entry(
        4,
        "brief",
        "Closing brief: 2 watches checked, 1 alert posted.",
        {},
        "b4",
        20,
      ),
      // Finished research is in the thread, not an unprompted arrival.
      entry(
        5,
        "action",
        "Backtest completed.",
        { job_id: "j5", operation: "backtest" },
        "a5",
        8,
      ),
      entry(
        6,
        "brief",
        "Morning brief: nothing is scheduled today.",
        { routine: "morning_brief" },
        "m6",
        3,
      ),
    ]);
    await mockWatches(page, []);
    await openWorkspace(page);
    await expect(
      page.getByRole("heading", {
        level: 1,
        name: "3 new updates.",
      }),
    ).toBeVisible();
    // One quiet marker sits before the first message that came in.
    const marker = page.locator(".new-marker");
    await expect(marker).toHaveCount(1);
    await expect(marker).toHaveText("3 new");
    await expect(
      page.locator(".new-marker + #entry-3, .new-marker + .msg"),
    ).toHaveCount(1);
    // Each arrival is the marmot's own message, captioned by its kind.
    await expect(page.locator("#entry-3 .bubble-kind")).toHaveText(
      "Price alert",
    );
    await expect(page.locator("#entry-4 .bubble-kind")).toHaveText(
      "Closing brief",
    );
    await expect(page.locator("#entry-6 .bubble-kind")).toHaveText(
      "Morning brief",
    );
    // New activity is shown in words, in the sidebar badge and by the marmot.
    await expect(
      navigation(page).getByRole("link", { name: /^Today\s*3\s*new/ }),
    ).toBeVisible();
    await expect(page.locator(".mascot-card")).toHaveAttribute(
      "data-reason",
      "alert",
    );
    await expect(page.locator(".mascot-status")).toHaveText("New on Today");
    // After Today has been on screen for a few seconds the updates count as
    // seen, but the marker stays for the rest of the visit.
    await expect
      .poll(() => timeline.seenCalls, { timeout: 12000 })
      .toEqual([6]);
    await expect(
      navigation(page).getByRole("link", { name: "Today", exact: true }),
    ).toBeVisible();
    await expect(marker).toHaveCount(1);
    await page.reload();
    await expect(
      page.getByRole("heading", { level: 1, name: "All quiet." }),
    ).toBeVisible();
  });

  test("a delivered catch-up counts everything before it as caught up", async ({
    page,
  }) => {
    const timeline = await mockTimeline(page, [
      entry(1, "watch", "Old alert", {}, "w1", 90),
      entry(2, "brief", "Old brief", {}, "b2", 80),
      entry(
        3,
        "assistant",
        "Recap of the first two.",
        { catch_up_through: 2 },
        "r3",
        70,
      ),
      entry(4, "watch", "A fresh alert.", {}, "w4", 5),
    ]);
    await mockWatches(page, []);
    await openWorkspace(page);
    await expect(
      page.getByRole("heading", {
        level: 1,
        name: "1 new update.",
      }),
    ).toBeVisible();
    await expect(page.locator(".new-marker")).toHaveText("1 new");
    // The recap counted as seen: the marker moves through what it covered.
    await expect.poll(() => timeline.seenCalls[0]).toBe(2);
  });

  test("a first visit reads as a welcome, with the message box under the greeting", async ({
    page,
  }) => {
    await mockTimeline(page, []);
    await mockWatches(page, []);
    await openWorkspace(page);
    await expect(
      page.getByRole("heading", { level: 1, name: "What are we researching?" }),
    ).toBeVisible();
    // Nothing has been said yet, so the box sits in the middle with the chips
    // beneath it, and there is only one message box on the screen.
    await expect(page.locator(".ask-bar.home")).toHaveCount(1);
    await expect(page.locator(".ask-bar.dock")).toHaveCount(0);
    await expect(page.getByLabel("Message Quantara")).toHaveCount(1);
    const box = (await page.locator(".composer").boundingBox())!;
    const strip = (await chips(page).boundingBox())!;
    expect(strip.y).toBeGreaterThan(box.y + box.height);
    await expect(page.locator("ol.thread > li")).toHaveCount(0);
  });
});

test.describe("suggestions", () => {
  test("come from the account's real state and open the right tool", async ({
    page,
  }) => {
    await mockTimeline(page, settledTimeline());
    await page.route("**/api/portfolios", (r) => r.fulfill({ json: [] }));
    await page.route("**/api/market", (r) => r.fulfill({ json: [] }));
    await mockWatches(page, []);
    await openWorkspace(page);
    const list = chips(page);
    await expect(list.getByRole("button")).toHaveCount(3);
    await expect(list.getByRole("button").nth(0)).toContainText(
      "Create your first portfolio",
    );
    await expect(list.getByRole("button").nth(1)).toContainText(
      "Add market history",
    );
    await expect(list.getByRole("button").nth(2)).toContainText(
      "Set a market watch",
    );
    // The reason is kept for a tooltip, not printed as more words.
    await expect(list.getByRole("button").nth(1)).toHaveAttribute(
      "title",
      /simulations/,
    );
    await list.getByRole("button", { name: /Add market history/ }).click();
    await expect(page).toHaveURL(/#tools\/market-fetch$/);
    await expect(
      page.getByRole("region", { name: "Fetch price history", exact: true }),
    ).toBeVisible();
    // Closing returns to where the tool was opened from.
    await page.getByRole("button", { name: "Close tool" }).click();
    await expect(page).toHaveURL(/#today$/);
    await expect(
      page.getByRole("region", { name: "Conversation" }),
    ).toBeVisible();
  });

  test("a set-up account is not nagged", async ({ page }) => {
    await mockTimeline(page, settledTimeline());
    await mockWatches(page, [
      {
        id: "w1",
        symbol: "AMD",
        direction: "below",
        percent: 3,
        enabled: true,
        status: "Watching",
      },
    ]);
    await page.route("**/api/portfolios", (r) =>
      r.fulfill({
        json: [
          {
            id: "p1",
            name: "Core",
            currency: "USD",
            balance: {
              cash: 10,
              currency: "USD",
              holdings: { AAPL: 1 },
              accounts: {},
            },
            transactions: [],
          },
        ],
      }),
    );
    await page.route("**/api/market", (r) =>
      r.fulfill({ json: [{ id: "m1", name: "Daily", symbols: ["AAPL"] }] }),
    );
    await openWorkspace(page);
    await expect(
      page.getByRole("heading", { level: 1, name: "All quiet." }),
    ).toBeVisible();
    await expect(chips(page)).toHaveCount(0);
    // What it is watching is one touch away, as the marmot's own message.
    const menu = await openMarmotMenu(page);
    await menu.getByRole("menuitem", { name: /What are you watching/ }).click();
    const note = page.locator("#watch-note");
    await expect(note).toContainText("AMD");
    await expect(note).toContainText("below 3%");
  });

  test("a stale price feed is flagged in words and can be checked in one tap", async ({
    page,
  }) => {
    await mockTimeline(page, settledTimeline());
    await mockWatches(page, [
      {
        id: "w1",
        symbol: "NVDA",
        direction: "above",
        percent: 5,
        enabled: true,
        status: "Price feed stale or unavailable",
      },
    ]);
    await openWorkspace(page);
    const menu = await openMarmotMenu(page);
    await menu.getByRole("menuitem", { name: /What are you watching/ }).click();
    await expect(page.locator("#watch-note")).toContainText(
      "Price feed stale or unavailable",
    );
    await chips(page)
      .getByRole("button", { name: /Check the NVDA price feed/ })
      .click();
    await expect(
      page.getByRole("region", { name: "Set a market watch", exact: true }),
    ).toBeVisible();
  });

  test("a failed job offers a retry, and catch-up sends the request", async ({
    page,
  }) => {
    await mockTimeline(page, [
      ...settledTimeline(),
      entry(3, "watch", "An alert you have not seen.", {}, "w3", 3),
    ]);
    await mockWatches(page, [
      {
        id: "w1",
        symbol: "AMD",
        direction: "below",
        percent: 3,
        enabled: true,
        status: "Watching",
      },
    ]);
    const failed = {
      id: "failed-backtest",
      operation: "backtest",
      arguments: {},
      status: "failed",
      progress: 0.3,
      message: "Failed",
      created_at: new Date(Date.now() - 60_000).toISOString(),
      updated_at: new Date(Date.now() - 30_000).toISOString(),
      error: "Dataset is missing",
      result: null,
      details: {},
    };
    await page.route("**/api/jobs?include_results=false", (r) =>
      r.fulfill({ json: [failed] }),
    );
    await openWorkspace(page);
    const list = chips(page);
    await expect(list.getByRole("button").nth(0)).toContainText(
      "Retry backtest",
    );
    await expect(list.getByRole("button").nth(0)).toHaveAttribute(
      "title",
      /Dataset is missing/,
    );

    const retry = page.waitForRequest(
      (r) =>
        r.method() === "POST" &&
        r.url().endsWith("/api/jobs/failed-backtest/retry"),
    );
    await page.route("**/api/jobs/failed-backtest/retry", (r) =>
      r.fulfill({ json: { ...failed, status: "running", error: null } }),
    );
    await list.getByRole("button", { name: /Retry backtest/ }).click();
    await retry;

    const sent = page.waitForRequest(
      (r) =>
        r.method() === "POST" && r.url().endsWith("/api/companion/messages"),
    );
    await page.route("**/api/companion/messages", (r) =>
      r.fulfill({ json: runningChatJob() }),
    );
    await list.getByRole("button", { name: /Catch me up/ }).click();
    expect((await sent).postDataJSON().message).toBe("Catch me up");
  });
});
test.describe("tools", () => {
  test("open from the Tools screen, the ask bar, the portfolio, a feed entry and an address", async ({
    page,
  }) => {
    await mockTimeline(page, [
      ...settledTimeline(),
      entry(
        3,
        "assistant",
        "Set up the watch.",
        { tool_id: "watches" },
        "n3",
        400,
      ),
    ]);
    await openWorkspace(page);
    const region = (name: string) =>
      page.getByRole("region", { name, exact: true });

    // 1. The Tools screen.
    await goTo(page, "Tools");
    await page
      .locator("section[aria-labelledby='group-Strategies']")
      .getByRole("link", { name: "Run a backtest" })
      .click();
    await expect(page).toHaveURL(/#tools\/backtest$/);
    await expect(region("Run a backtest")).toBeVisible();
    // Closing a tool opened from Tools goes back to Tools.
    await page.getByRole("button", { name: "Close tool" }).click();
    await expect(page).toHaveURL(/#tools$/);

    // 2. The ask bar's picker, from the keyboard.
    await goTo(page, "Today");
    const draft = page.getByLabel("Message Quantara");
    await draft.focus();
    await draft.press("/");
    const picker = page.getByRole("dialog", { name: "Research tools" });
    await picker.getByRole("searchbox").fill("forecast");
    await picker
      .getByRole("button", { name: "Forecast cash flow", exact: true })
      .click();
    await expect(region("Forecast cash flow")).toBeVisible();

    // 3. The portfolio screen's own actions.
    await goTo(page, "Portfolio");
    await page.getByRole("button", { name: /Risk & allocation/ }).click();
    await expect(region("Analyze portfolio risk")).toBeVisible();

    // 4. A link inside a feed entry.
    await goTo(page, "Today");
    await page
      .locator("#entry-3")
      .getByRole("button", { name: "Set a market watch" })
      .click();
    await expect(region("Set a market watch")).toBeVisible();
    await page.getByRole("button", { name: "Close tool" }).click();
    await expect(page).toHaveURL(/#today$/);

    // 5. An address, including after a reload.
    await page.goto("/#tools/tax");
    await page.reload();
    await expect(region("Research Canadian tax")).toBeVisible();
  });

  test("every tool is listed on the Tools screen and opens from it", async ({
    page,
  }) => {
    test.setTimeout(150000);
    await mockTimeline(page, []);
    await page.goto("/#tools");
    const pages = tools.filter((t) => t.id !== "catch-up");
    // All tools appear, each once under its group (catch-up is an action button).
    const groups = [...new Set(tools.map((t) => t.group))];
    for (const group of groups) {
      const section = page.locator(`section[aria-labelledby="group-${group}"]`);
      await expect(section).toBeVisible();
      const expected = tools.filter((t) => t.group === group);
      await expect(section.locator(".tool-row")).toHaveCount(expected.length);
    }
    await expect(
      page.locator(".tool-rows").getByRole("button", { name: "Catch me up" }),
    ).toBeVisible();
    for (const tool of pages) {
      const row = page
        .locator(`section[aria-labelledby="group-${tool.group}"]`)
        .getByRole("link", { name: tool.name, exact: true });
      await row.click();
      await expect(
        page.getByRole("region", { name: tool.name, exact: true }),
      ).toBeVisible();
      await page.goBack();
      await expect(page.getByRole("heading", { name: "Tools" })).toBeVisible();
    }
  });

  test("the Tools screen searches by name, description and group", async ({
    page,
  }) => {
    await mockTimeline(page, []);
    await page.goto("/#tools");
    const search = page.getByPlaceholder("Search tools…");
    await search.fill("historical bars csv");
    await expect(page.locator(".tool-row")).toHaveCount(1);
    await expect(
      page
        .locator(".tool-row")
        .getByText("Import price history", { exact: true }),
    ).toBeVisible();
    await search.fill("planning");
    await expect(page.locator(".tool-row")).toHaveCount(3);
    await search.fill("no-such-tool-xyz");
    await expect(page.locator(".tools-body").getByRole("status")).toContainText(
      "No tools match",
    );
    await page.getByRole("button", { name: "Clear search" }).click();
    await expect(
      page.getByRole("heading", { name: "Start with these" }),
    ).toBeVisible();
    // The few most useful tools are prominent.
    await expect(page.locator(".tool-tile")).toHaveCount(5);
    // Enter opens a single match.
    await search.fill("risk");
    await expect(page.locator(".tool-row")).toHaveCount(1);
    await search.press("Enter");
    await expect(
      page.getByRole("region", { name: "Analyze portfolio risk", exact: true }),
    ).toBeVisible();
  });

  test("a tool's result is kept when you leave the screen and come back", async ({
    page,
  }) => {
    await mockTimeline(page, []);
    await openWorkspace(page);
    await openAction(page, "Load research demo");
    await page.getByRole("button", { name: "Load demo data" }).click();
    await expect(
      page.getByRole("heading", { name: "Recorded result" }),
    ).toBeVisible();
    await goTo(page, "Settings");
    await page.goBack();
    await expect(
      page.getByRole("heading", { name: "Recorded result" }),
    ).toBeVisible();
  });
});

test.describe("the ask bar", () => {
  test("is on every screen, and a question asked elsewhere shows up on Today", async ({
    page,
  }) => {
    await mockTimeline(page, settledTimeline());
    await openWorkspace(page);
    const sent = page.waitForRequest(
      (r) =>
        r.method() === "POST" && r.url().endsWith("/api/companion/messages"),
    );
    await page.route("**/api/companion/messages", (r) =>
      r.fulfill({ json: runningChatJob({ phase: "generating" }) }),
    );
    for (const name of ["Portfolio", "Tools", "Settings"] as const) {
      await goTo(page, name);
      await expect(page.getByLabel("Message Quantara")).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Tools", exact: true }),
      ).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Attach research PDF" }),
      ).toBeVisible();
      await expect(page.getByRole("button", { name: "Context" })).toBeVisible();
    }
    await page
      .getByLabel("Message Quantara")
      .fill("How is my portfolio doing?");
    await page.getByRole("button", { name: "Send message" }).click();
    const body = (await sent).postDataJSON();
    expect(body.message).toBe("How is my portfolio doing?");
    expect(body.use_rag).toBe(true);
    await expect(page).toHaveURL(/#today$/);
    await expect(page.getByLabel("Message Quantara")).toHaveValue("");
  });

  for (const start of ["#today", "#tools"])
    test(`the reply being worked on is brought into view on a phone, asked from ${start}`, async ({
      page,
    }) => {
      await page.setViewportSize({ width: 390, height: 844 });
      const job = runningChatJob({
        phase: "generating",
        steps: [{ role: "Researcher", activity: "Wrote a search query" }],
      });
      const timeline = await mockTimeline(page, [
        ...settledTimeline(),
        entry(3, "watch", "An alert.", {}, "w3", 40),
        entry(4, "brief", "A closing brief.", {}, "b4", 30),
        entry(5, "action", "Backtest completed.", { job_id: "j5" }, "a5", 20),
      ]);
      await mockWatches(page, []);
      await page.goto("/" + start);
      await expect(page.getByLabel("Message Quantara")).toBeVisible();
      await page.route("**/api/companion/messages", (route) => {
        timeline.entries.push(
          entry(6, "user", "What changed?", { job_id: job.id }, "ask:live", 0),
        );
        return route.fulfill({ json: job });
      });
      await mockRunningJob(page, job);
      await page.getByLabel("Message Quantara").fill("What changed?");
      await page.getByRole("button", { name: "Send message" }).click();
      await expect(page).toHaveURL(/#today$/);
      await expect(page.locator(".streaming-reply")).toBeInViewport({
        timeout: 10000,
      });
      await expect(page.locator("#entry-6")).toBeInViewport();
    });
});

test.describe("the marmot", () => {
  test("the sidebar says in words what it is doing", async ({ page }) => {
    await mockTimeline(page, settledTimeline());
    await openWorkspace(page);
    const card = page.locator(".mascot-card");
    const status = page.locator(".mascot-status");
    const draft = page.getByLabel("Message Quantara");
    await draft.fill("What changed?");
    await expect(card).toHaveAttribute("data-reason", "listening");
    await expect(status).toHaveText("Listening…");
    await draft.fill("");
    await expect(card).not.toHaveAttribute("data-reason", "listening");
  });

  test("it works while a reply runs", async ({ page }) => {
    const job = runningChatJob({ phase: "generating" });
    await mockTimeline(page, [
      entry(1, "user", "What changed?", { job_id: job.id }, "ask:live", 1),
    ]);
    await mockRunningJob(page, job);
    await openWorkspace(page);
    await expect(page.locator(".mascot-card")).toHaveAttribute(
      "data-reason",
      "research",
    );
    await expect(page.locator(".mascot-status")).toContainText(
      "Reviewing the evidence",
    );
  });

  test("something new on another screen shows a notice, an alert pose and a way back", async ({
    page,
  }) => {
    test.setTimeout(60000);
    const timeline = await mockTimeline(page, settledTimeline());
    await mockWatches(page, []);
    await page.goto("/#tools");
    await expect(page.getByRole("heading", { name: "Tools" })).toBeVisible();
    // Let the first load settle, then something arrives.
    await expect(page.locator(".arrival-notice")).toHaveCount(0);
    timeline.entries.push(
      entry(
        3,
        "watch",
        "**QQQ** rose 4.8% from the previous close.",
        {},
        "w3",
        0,
      ),
    );
    const notice = page.locator(".arrival-notice");
    await expect(notice).toBeVisible({ timeout: 15000 });
    await expect(notice).toContainText("Price alert");
    await expect(notice).toContainText(
      "QQQ rose 4.8% from the previous close.",
    );
    await expect(page.locator(".mascot-card")).toHaveAttribute(
      "data-reason",
      /presenting|alert/,
    );
    await expect(page.locator(".mascot-status")).toHaveText(
      /New reply|New on Today/,
    );
    // It stays an alert until you look, and the badge counts it.
    await expect(page.locator(".mascot-card")).toHaveAttribute(
      "data-reason",
      "alert",
      {
        timeout: 15000,
      },
    );
    await expect(
      navigation(page).getByRole("link", { name: /^Today\s*1\s*new/ }),
    ).toBeVisible();
    await notice.getByRole("button", { name: "Show me" }).click();
    await expect(page).toHaveURL(/#today$/);
    await expect(page.locator("#entry-3")).toBeInViewport();
    await expect(page.locator(".arrival-notice")).toHaveCount(0);
  });

  test("the notice can be dismissed and never covers the ask bar", async ({
    page,
  }) => {
    const timeline = await mockTimeline(page, settledTimeline());
    await page.goto("/#settings");
    await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();
    timeline.entries.push(
      entry(3, "brief", "Closing brief: nothing to report.", {}, "b3", 0),
    );
    const notice = page.locator(".arrival-notice");
    await expect(notice).toBeVisible({ timeout: 15000 });
    const n = (await notice.boundingBox())!;
    const bar = (await page.locator(".ask-bar").boundingBox())!;
    expect(n.y + n.height).toBeLessThanOrEqual(bar.y + 1);
    await notice.getByRole("button", { name: "Dismiss notice" }).click();
    await expect(notice).toHaveCount(0);
  });

  test("at most two live marmots are on screen, and only one is announced", async ({
    page,
  }) => {
    await mockTimeline(page, settledTimeline());
    await openWorkspace(page);
    await expect(page.locator(".marmot-view")).toHaveCount(2);
    // The figures are decoration; the one button that names the marmot is
    // what assistive technology meets.
    await expect(page.getByRole("img", { name: /alpine marmot/ })).toHaveCount(
      0,
    );
    await expect(
      page.getByRole("button", { name: /Quantara.s marmot/ }),
    ).toHaveCount(1);
    for (const name of ["Portfolio", "Tools", "Settings"] as const) {
      await goTo(page, name);
      expect(await page.locator(".marmot-view").count()).toBeLessThanOrEqual(2);
    }
  });

  test("reduced motion stops the marmot's moving parts", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    const job = runningChatJob({
      phase: "generating",
      steps: [{ role: "Researcher", activity: "Wrote a query" }],
    });
    await mockTimeline(page, [
      entry(1, "user", "What changed?", { job_id: job.id }, "ask:live", 1),
    ]);
    await mockRunningJob(page, job);
    await openWorkspace(page);
    await expect(page.locator(".streaming-reply")).toBeVisible();
    await page.locator(".streaming-reply details.trail > summary").click();
    await expect(page.locator(".marmot-view").first()).toHaveAttribute(
      "data-renderer",
      "portrait",
    );
    expect(
      await page
        .locator(".marmot-avatar.is-working img")
        .evaluate((el) => getComputedStyle(el).animationName),
    ).toBe("none");
    expect(
      await page
        .locator(".trail-steps li[data-state='active']")
        .first()
        .evaluate((el) => getComputedStyle(el, "::before").animationName),
    ).toBe("none");
    expect(
      await page
        .locator(".hello h1")
        .evaluate((el) => getComputedStyle(el).animationName),
    ).toBe("none");
  });

  test("the sign-in screen has the marmot too", async ({ page }) => {
    await page.context().clearCookies();
    await page.goto("/#assistant");
    await expect(page.getByLabel("Password", { exact: true })).toBeVisible();
    await expect(page.locator(".login-art .marmot-view")).toBeVisible();
    await expect(page.locator(".login-card .marmot-avatar")).toBeVisible();
  });
});
