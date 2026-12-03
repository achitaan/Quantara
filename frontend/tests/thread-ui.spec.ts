import { test, expect, openWorkspace, goTo } from "./fixtures";
import {
  entry,
  mockRunningJob,
  mockTimeline,
  mockWatches,
  runningChatJob,
} from "./mocks";

const DAY = 1440;
// Fixed clock times on the calendar, so a test run just after midnight still
// sees yesterday's messages as yesterday's.
const at = (daysAgo: number, hour: number, minute = 0) =>
  new Date(
    new Date().getFullYear(),
    new Date().getMonth(),
    new Date().getDate() - daysAgo,
    hour,
    minute,
  ).toISOString();
const when = (e: ReturnType<typeof entry>, iso: string) => ({
  ...e,
  created_at: iso,
});
const rich = () => [
  when(
    entry(1, "user", "How did the strategy do?", { job_id: "j1" }, "ask:a"),
    at(1, 21, 0),
  ),
  when(
    entry(
      2,
      "assistant",
      "It returned **4.2%** [report:r1].",
      {
        reply_to: "ask:a",
        steps: [{ role: "Reviewer", activity: "Checked 1 claim" }],
      },
      "reply:a",
    ),
    at(1, 21, 2),
  ),
  when(entry(3, "assistant", "Drawdown was 6.4%.", {}, "extra"), at(1, 21, 3)),
  when(
    entry(4, "brief", "Quiet overnight.", { routine: "morning_brief" }, "m4"),
    at(0, 8, 0),
  ),
  when(entry(5, "watch", "**AMD** fell 3.4%.", {}, "w5"), at(0, 8, 10)),
  when(entry(6, "brief", "Two watches checked.", {}, "b6"), at(0, 8, 20)),
  when(
    entry(
      7,
      "action",
      "Backtest completed.",
      { job_id: "jb", operation: "backtest" },
      "a7",
    ),
    at(0, 8, 30),
  ),
  when(entry(8, "user", "Thanks.", { job_id: "j8" }, "ask:8"), at(0, 9, 30)),
];
test.describe("the conversation reads like a text thread", () => {
  test("each kind of entry has a side, a sender and a name", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await mockTimeline(page, rich());
    await mockWatches(page, []);
    await openWorkspace(page);
    const mid = (await page.locator(".thread-inner").boundingBox())!;
    const middle = mid.x + mid.width / 2;
    const expected: [number, string, string, string | null][] = [
      // id, side, sender spoken to screen readers, caption
      [1, "you", "You", null],
      [2, "marmot", "Quantara", null],
      [3, "marmot", "Quantara", null],
      [4, "marmot", "Quantara", "Morning brief"],
      [5, "marmot", "Quantara", "Price alert"],
      [6, "marmot", "Quantara", "Closing brief"],
      [7, "marmot", "Quantara", "Research result"],
      [8, "you", "You", null],
    ];
    for (const [id, side, sender, caption] of expected) {
      const msg = page.locator("#entry-" + id);
      await expect(msg, "entry " + id).toHaveAttribute("data-side", side);
      // Not by side or colour alone: each bubble announces who is speaking.
      await expect(msg.locator(".bubble > .sr-only")).toHaveText(
        new RegExp("^" + sender),
      );
      if (caption)
        await expect(msg.locator(".bubble-kind")).toHaveText(caption);
      else await expect(msg.locator(".bubble-kind")).toHaveCount(0);
      const box = (await msg.locator(".bubble").boundingBox())!;
      if (side === "you")
        expect(box.x + box.width / 2, "right").toBeGreaterThan(middle);
      else expect(box.x + box.width / 2, "left").toBeLessThan(middle);
    }
    // The thread is a list of messages, and the conversation is a region.
    await expect(page.getByRole("list", { name: "Messages" })).toBeVisible();
    await expect(
      page.getByRole("region", { name: "Conversation" }),
    ).toBeVisible();
    // A proactive message is the marmot's own: same bubble, not a card.
    for (const id of [4, 5, 6, 7])
      expect(
        await page
          .locator("#entry-" + id + " .bubble")
          .evaluate((el) =>
            parseFloat(getComputedStyle(el).borderTopLeftRadius),
          ),
      ).toBeGreaterThanOrEqual(8);
  });

  test("messages group by sender, with one avatar and joined corners", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await mockTimeline(page, rich());
    await mockWatches(page, []);
    await openWorkspace(page);
    // 2, 3 are one group; 4, 5, 6, 7 another (brief, alert, brief, result).
    const avatars = page.locator(".msg.marmot .marmot-avatar");
    await expect(avatars).toHaveCount(2);
    await expect(page.locator("#entry-2")).toHaveClass(/first/);
    await expect(page.locator("#entry-3")).toHaveClass(/last/);
    await expect(page.locator("#entry-5")).toHaveClass(/middle/);
    const radius = (id: number, corner: string) =>
      page
        .locator("#entry-" + id + " .bubble")
        .evaluate(
          (el, c) =>
            parseFloat(getComputedStyle(el)[c as "borderTopLeftRadius"]),
          corner,
        );
    // The first bubble keeps its top round and flattens where the next joins.
    expect(await radius(2, "borderTopLeftRadius")).toBeGreaterThan(16);
    expect(await radius(2, "borderBottomLeftRadius")).toBeLessThan(12);
    expect(await radius(3, "borderTopLeftRadius")).toBeLessThan(12);
    expect(await radius(3, "borderBottomLeftRadius")).toBeGreaterThan(16);
    // Tighter spacing inside a group than between groups.
    const gap = async (a: number, b: number) => {
      const x = (await page.locator("#entry-" + a).boundingBox())!;
      const y = (await page.locator("#entry-" + b).boundingBox())!;
      return y.y - (x.y + x.height);
    };
    expect(await gap(2, 3)).toBeLessThan(await gap(3, 4));
    expect(await gap(1, 2)).toBeGreaterThan(await gap(2, 3));
  });

  test("days and long silences get a quiet stamp, not every bubble", async ({
    page,
  }) => {
    await mockTimeline(page, rich());
    await mockWatches(page, []);
    await openWorkspace(page);
    const stamps = page.locator(".stamp");
    // Yesterday's exchange, today's morning, the afternoon result and the reply.
    await expect(stamps.first()).toContainText("Yesterday");
    await expect(stamps.filter({ hasText: "Today" })).toHaveCount(1);
    expect(await stamps.count()).toBeLessThan(
      await page.locator(".msg").count(),
    );
    await expect(stamps.first().locator("time")).toHaveAttribute(
      "datetime",
      /T/,
    );
  });

  test("a result, news and a tool link hang under the bubble within its width", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1100, height: 900 });
    const wide = Array.from({ length: 3 }, (_, i) => ({
      date: "2026-01-0" + (i + 1) + " a long description that keeps going",
      net_flow: 1000 + i,
      balance: 2000 + i,
      lower: 1500,
      upper: 2500,
      shortfall: "No shortfall is expected anywhere in this long window",
    }));
    await page.route("**/api/jobs/jb", (route) =>
      route.fulfill({
        json: {
          id: "jb",
          operation: "backtest",
          status: "complete",
          progress: 1,
          message: "Complete",
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
          arguments: { initial_capital: 100000 },
          result: { forecast: wide },
          details: {},
        },
      }),
    );
    await mockTimeline(page, [
      entry(
        1,
        "assistant",
        "A_very_long_unbroken_word_" + "x".repeat(200),
        { tool_id: "watches", warning: "One figure could not be verified." },
        "a1",
        5,
      ),
      entry(
        2,
        "action",
        "Backtest completed.",
        { job_id: "jb", operation: "backtest" },
        "a2",
        4,
      ),
    ]);
    await openWorkspace(page);
    const inner = (await page.locator(".thread-inner").boundingBox())!;
    const within = async (selector: string) => {
      const box = (await page.locator(selector).first().boundingBox())!;
      expect(box.x, selector).toBeGreaterThanOrEqual(inner.x - 1);
      expect(box.x + box.width, selector).toBeLessThanOrEqual(
        inner.x + inner.width + 1,
      );
      return box;
    };
    // A long word wraps inside a bubble no wider than a readable measure.
    const bubble = await within("#entry-1 .bubble");
    expect(bubble.width).toBeLessThanOrEqual(38 * 16 + 2);
    await within("#entry-1 .attach.warning");
    await within("#entry-1 .tool-chip");
    // The wide table scrolls inside its attachment, not across the page.
    await page.locator("#entry-2 .chat-evidence > summary").click();
    const attachment = await within("#entry-2 .attach.result");
    expect(attachment.width).toBeLessThanOrEqual(38 * 16 + 2);
    const scroller = page
      .locator("#entry-2 .attach.result .table-scroll")
      .first();
    await expect(scroller).toBeVisible();
    const metrics = await scroller.evaluate((el) => ({
      wide: el.scrollWidth,
      shown: el.clientWidth,
    }));
    expect(metrics.wide).toBeGreaterThan(metrics.shown);
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
  });
});

test.describe("a reply in progress", () => {
  const job = () =>
    runningChatJob({
      phase: "generating",
      steps: [
        { role: "Researcher", activity: "Wrote a search query" },
        { role: "Retrieval", activity: "Found 3 passages" },
      ],
    });

  test("is the marmot typing, with the live steps one touch away, and Stop in reach", async ({
    page,
  }) => {
    const live = job();
    await mockTimeline(page, [
      entry(1, "user", "What changed?", { job_id: live.id }, "ask:live", 1),
    ]);
    await mockRunningJob(page, live);
    let stopped = false;
    await page.route("**/api/jobs/" + live.id + "/cancel", (route) => {
      stopped = true;
      return route.fulfill({ json: { ...live, status: "cancelled" } });
    });
    await openWorkspace(page);
    const typing = page.locator(".streaming-reply");
    await expect(typing.locator(".bubble.typing .typing-dots i")).toHaveCount(
      3,
    );
    // The marmot's side, with its avatar, after your question.
    await expect(typing).toHaveAttribute("data-side", "marmot");
    await expect(typing.locator(".marmot-avatar")).toBeVisible();
    // Your question shows it was sent, because it was.
    await expect(page.locator("#entry-1 .msg-status")).toHaveText("Sent");
    await expect(page.locator("#entry-1")).toHaveAttribute("data-side", "you");
    // Steps are closed until asked for, and then in order.
    const steps = typing.getByRole("list", { name: "Steps so far" });
    await expect(steps).toBeHidden();
    await typing.locator("details.trail > summary").click();
    await expect(steps.getByRole("listitem")).toHaveCount(3);
    await typing.getByRole("button", { name: "Stop" }).click();
    await expect.poll(() => stopped).toBe(true);
  });

  test("keeps the dots still when motion is reduced", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    const live = job();
    await mockTimeline(page, [
      entry(1, "user", "What changed?", { job_id: live.id }, "ask:live", 1),
    ]);
    await mockRunningJob(page, live);
    await openWorkspace(page);
    const dot = page.locator(".streaming-reply .typing-dots i").first();
    await expect(dot).toBeVisible();
    expect(await dot.evaluate((el) => getComputedStyle(el).animationName)).toBe(
      "none",
    );
  });
});

test.describe("scrolling", () => {
  test("opens at the newest message and loads earlier ones without moving you", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1100, height: 700 });
    const recent = Array.from({ length: 30 }, (_, i) =>
      entry(
        100 + i,
        i % 2 ? "assistant" : "user",
        "Message number " + (100 + i) + " with some words to fill the bubble.",
        {},
        "k" + i,
        300 - i * 5,
      ),
    );
    const older = Array.from({ length: 10 }, (_, i) =>
      entry(
        50 + i,
        i % 2 ? "assistant" : "user",
        "Older message " + (50 + i),
        {},
        "o" + i,
        DAY + 100 - i,
      ),
    );
    await page.route("**/api/companion/inbox*", (r) =>
      r.fulfill({ json: { unseen_count: 0, last_seen_id: null, entries: [] } }),
    );
    await mockWatches(page, []);
    await page.route("**/api/companion/timeline*", (route) => {
      const url = new URL(route.request().url());
      if (url.searchParams.has("before"))
        return route.fulfill({ json: { entries: older, before: null } });
      if (url.searchParams.has("after"))
        return route.fulfill({ json: { entries: [], before: null } });
      return route.fulfill({ json: { entries: recent, before: 50 } });
    });
    await openWorkspace(page);
    const scroller = page.locator(".thread-scroll");
    await expect(page.locator("#entry-129")).toBeInViewport();
    expect(
      await scroller.evaluate(
        (el) => el.scrollHeight - el.scrollTop - el.clientHeight,
      ),
    ).toBeLessThan(4);
    // Scroll up to the top, remember where a message is, load earlier ones.
    await scroller.evaluate((el) => (el.scrollTop = 0));
    const anchor = page.locator("#entry-100");
    await expect(
      page.getByRole("button", { name: "Earlier messages" }),
    ).toBeVisible();
    const before = (await anchor.boundingBox())!.y;
    await page.getByRole("button", { name: "Earlier messages" }).click();
    await expect(page.locator("#entry-50")).toHaveCount(1);
    await expect
      .poll(async () => Math.abs((await anchor.boundingBox())!.y - before))
      .toBeLessThan(3);
  });

  test("a message that arrives while you read above waits behind a button", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1100, height: 600 });
    const lots = Array.from({ length: 24 }, (_, i) =>
      entry(
        i + 1,
        i % 2 ? "assistant" : "user",
        "Line " + (i + 1) + " of a long chat",
        {},
        "k" + i,
        400 - i,
      ),
    );
    const timeline = await mockTimeline(page, lots);
    await mockWatches(page, []);
    await openWorkspace(page);
    await page.locator(".thread-scroll").evaluate((el) => (el.scrollTop = 0));
    timeline.entries.push(
      entry(99, "assistant", "Something new for you.", {}, "n99", 0),
    );
    const jump = page.getByRole("button", { name: /New messages/ });
    await expect(jump).toBeVisible({ timeout: 12000 });
    expect(
      await page.locator(".thread-scroll").evaluate((el) => el.scrollTop),
    ).toBeLessThan(50);
    await jump.click();
    await expect(page.locator("#entry-99")).toBeInViewport();
  });
});

test.describe("on a phone", () => {
  test("the thread is the screen: top bar, messages, composer, tabs", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await mockTimeline(page, rich());
    await mockWatches(page, []);
    await openWorkspace(page);
    const box = async (selector: string) =>
      (await page.locator(selector).first().boundingBox())!;
    const head = await box(".rail-head");
    const scroller = await box(".thread-scroll");
    const ask = await box(".ask-bar");
    const tabs = (await page
      .getByRole("navigation", { name: "Workspace", exact: true })
      .boundingBox())!;
    expect(scroller.y).toBeGreaterThanOrEqual(head.y + head.height - 1);
    expect(ask.y).toBeGreaterThanOrEqual(scroller.y + scroller.height - 1);
    expect(tabs.y).toBeGreaterThanOrEqual(ask.y + ask.height - 1);
    // It opens at the newest message, above the composer.
    await expect(page.locator("#entry-8")).toBeInViewport();
    // Yours at the right, the marmot's at the left beside an avatar.
    const mine = await box("#entry-8 .bubble");
    expect(mine.x + mine.width).toBeGreaterThan(390 - 24);
    const theirs = await box("#entry-7 .bubble");
    const avatar = await box("#entry-4 .marmot-avatar");
    expect(theirs.x).toBeLessThan(60);
    expect(avatar.x).toBeLessThan(24);
    // Nothing is wider than the screen, and bubbles leave a margin opposite.
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
    expect(mine.width).toBeLessThanOrEqual(390 * 0.86);
    // The composer keeps its text at a size that does not trigger zoom.
    expect(
      await page
        .locator(".composer textarea")
        .evaluate((el) => parseFloat(getComputedStyle(el).fontSize)),
    ).toBeGreaterThanOrEqual(16);
    // Suggestion chips scroll sideways instead of wrapping into a tall block.
    const chips = page.getByRole("list", { name: "Suggestions" });
    if (await chips.count()) {
      const c = (await chips.boundingBox())!;
      expect(c.height).toBeLessThan(70);
    }
    await page.screenshot({
      path: "../runtime/thread-phone.png",
    });
  });

  test("the empty state is a greeting, the box and a few chips", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await mockTimeline(page, []);
    await mockWatches(page, []);
    await openWorkspace(page);
    await expect(
      page.getByRole("heading", { level: 1, name: "What are we researching?" }),
    ).toBeVisible();
    const h1 = (await page.locator(".hello h1").boundingBox())!;
    const composer = (await page.locator(".composer").boundingBox())!;
    expect(composer.y).toBeGreaterThan(h1.y + h1.height);
    expect(composer.x + composer.width).toBeLessThanOrEqual(390);
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
    await goTo(page, "Tools");
    await expect(page.locator(".ask-bar.dock")).toHaveCount(1);
  });
});

test.describe("soft design", () => {
  // The look is whitespace and soft fills: no rules between sections. A rule is
  // a visible border on the top or bottom edge of a wide box (form controls and
  // their own outlines excepted), an <hr>, or a thin separator element.
  const findRules = () => {
    const found: string[] = [];
    const visible = (colour: string) => {
      const m = colour.match(/rgba?\(([^)]+)\)/);
      if (!m) return false;
      const parts = m[1].split(/[ ,/]+/).map(Number);
      return parts.length < 4 || parts[3] > 0.02;
    };
    for (const el of Array.from(document.querySelectorAll("body *"))) {
      const box = el.getBoundingClientRect();
      if (box.width < 160 || box.height === 0) continue;
      if (el.closest("input, select, textarea, button, summary, svg, .sr-only"))
        continue;
      const style = getComputedStyle(el);
      if (el.tagName === "HR") found.push("hr");
      for (const side of ["Top", "Bottom"] as const) {
        const width = parseFloat(
          style[("border" + side + "Width") as "borderTopWidth"],
        );
        const kind = style[("border" + side + "Style") as "borderTopStyle"];
        const colour = style[("border" + side + "Color") as "borderTopColor"];
        if (width > 0 && kind !== "none" && visible(colour))
          found.push(
            el.tagName.toLowerCase() +
              "." +
              String(el.className).split(" ")[0] +
              " " +
              side,
          );
      }
      // A 1px element used as a line.
      if (
        box.height <= 1.5 &&
        box.width > 200 &&
        visible(style.backgroundColor)
      )
        found.push("line " + el.className);
    }
    return found;
  };

  const surfaces = [
    ["today with messages", "/#today", rich()],
    ["today, first visit", "/#today", []],
    ["tools", "/#tools", []],
    ["portfolio", "/#portfolio", []],
    ["settings", "/#settings", []],
    ["a tool", "/#tools/backtest", []],
  ] as const;
  for (const theme of ["light", "dark"] as const)
    for (const [name, address, entries] of surfaces)
      test(`no divider rules on ${name} (${theme})`, async ({ page }) => {
        await page.addInitScript(
          (t) => localStorage.setItem("quantara-theme", t),
          theme,
        );
        await page.setViewportSize({ width: 1280, height: 900 });
        await mockTimeline(page, [...entries]);
        await mockWatches(page, []);
        await page.goto(address);
        await expect(page.locator(".app-main")).toBeVisible();
        await page.waitForTimeout(700);
        expect(await page.evaluate(findRules)).toEqual([]);
        // The sidebar and the phone bars have none either.
        await page.setViewportSize({ width: 390, height: 844 });
        await page.waitForTimeout(300);
        expect(await page.evaluate(findRules)).toEqual([]);
      });

  test("no text is set smaller than a comfortable size", async ({ page }) => {
    await mockTimeline(page, rich());
    await mockWatches(page, []);
    for (const address of ["/#today", "/#tools", "/#settings"]) {
      await page.goto(address);
      await expect(page.locator(".app-main")).toBeVisible();
      await page.waitForTimeout(600);
      const small = await page.evaluate(() => {
        const out: string[] = [];
        for (const el of Array.from(document.querySelectorAll("body *"))) {
          if (el.closest(".sr-only, script, style, svg")) continue;
          const own = Array.from(el.childNodes).some(
            (n) => n.nodeType === 3 && (n.textContent ?? "").trim().length > 0,
          );
          if (!own) continue;
          const rect = el.getBoundingClientRect();
          if (rect.width === 0 || rect.height === 0) continue;
          const size = parseFloat(getComputedStyle(el).fontSize);
          if (size < 13)
            out.push(
              `${el.tagName.toLowerCase()}.${el.className} ${size}px "${(el.textContent ?? "").trim().slice(0, 24)}"`,
            );
        }
        return out;
      });
      expect(small, address).toEqual([]);
    }
    // Message text itself is body size.
    await page.goto("/#today");
    expect(
      await page
        .locator(".msg .bubble-body")
        .first()
        .evaluate((el) => parseFloat(getComputedStyle(el).fontSize)),
    ).toBeGreaterThanOrEqual(15);
  });
});
