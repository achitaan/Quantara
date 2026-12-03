import { test, expect, openWorkspace, goTo } from "./fixtures";
import {
  contrast,
  entry,
  mockRunningJob,
  mockTimeline,
  mockWatches,
  runningChatJob,
} from "./mocks";

const answerMeta = {
  reply_to: "ask:a",
  job_id: "j1",
  retrieval_mode: "local_embeddings",
  latency_seconds: 12.44,
  steps: [
    { role: "Researcher", activity: "Searched the documents for drawdown" },
    { role: "Reviewer", activity: "Checked 2 claims against the evidence" },
  ],
  tools: [
    {
      name: "run_backtest_summary",
      arguments: { strategy: "balanced", window: "test" },
      report_id: "r1",
    },
  ],
  sources: [
    {
      document_id: "d1",
      name: "Risk handbook",
      page: 4,
      text: "Maximum drawdown is the largest peak-to-trough decline.",
    },
  ],
  warning: "One figure could not be verified.",
};
const answer = (id: number, meta: Record<string, unknown> = answerMeta) =>
  entry(
    id,
    "assistant",
    "The strategy returned **4.2%** [report:r1]. Drawdown was 6.4% [doc:d1:p4].",
    meta,
    "reply:" + id,
    9,
  );
const question = (id: number, key = "ask:a") =>
  entry(id, "user", "How did the strategy do?", { job_id: "j1" }, key, 10);

test.describe("reasoning trail: finished entries", () => {
  test("is collapsed to one line and expands into one ordered trail", async ({
    page,
  }) => {
    await mockTimeline(page, [question(1), answer(2)]);
    await mockWatches(page, []);
    let evidenceRequests = 0;
    await page.route("**/api/companion/evidence/report/r1", (route) => {
      evidenceRequests++;
      return route.fulfill({
        json: { id: "r1", result: { marker: "saved evidence 42" } },
      });
    });
    await openWorkspace(page);
    const reply = page.locator("#entry-2");
    const trail = reply.locator("details.trail");
    await expect(trail).toHaveJSProperty("open", false);
    await expect(trail.locator("> summary")).toContainText(
      "How I worked this out",
    );
    await expect(trail.locator("> summary")).toContainText(
      "2 steps · 1 tool · 1 passage · 12.4s · 1 warning",
    );
    // Nothing is loaded until it is opened.
    expect(evidenceRequests).toBe(0);
    await expect(reply.getByText("Searched the documents")).toBeHidden();

    await trail.locator("> summary").click();
    // The parts come in the order the work happened. No reasoning heading
    // appears, because the backend recorded none.
    await expect(trail.locator("h3")).toHaveText([
      "What was done",
      "Tools used",
      "Document sources used",
      "Checks",
    ]);
    await expect(
      trail.getByRole("heading", { name: /reasoning/i }),
    ).toHaveCount(0);
    await expect(trail.locator(".trail-steps li")).toHaveText([
      /Researcher\s*Searched the documents for drawdown/,
      /Reviewer\s*Checked 2 claims against the evidence/,
    ]);
    const tool = trail.locator(".trail-list li");
    await expect(tool).toContainText("Run backtest summary");
    await expect(tool).toContainText("strategy balanced · window test");
    await expect(trail.locator("blockquote")).toContainText(
      "Risk handbook · page 4",
    );
    await expect(trail.locator("blockquote")).toContainText(
      "Maximum drawdown is the largest peak-to-trough decline.",
    );
    await expect(
      trail.getByText("Retrieval: local embeddings · 1 passage"),
    ).toBeVisible();
    await expect(trail.getByText("12.4s to answer")).toBeVisible();
    await expect(trail.locator(".trail-warning")).toHaveText(
      "One figure could not be verified.",
    );
    // The tool's saved result opens in place, from the trail.
    await tool.getByText("Open report").click();
    await expect.poll(() => evidenceRequests).toBe(1);
    await expect(tool.getByText("Loading evidence…")).toHaveCount(0);
  });

  test("shows the model's own reasoning as a separate, labelled part only when recorded", async ({
    page,
  }) => {
    await mockTimeline(page, [
      question(1),
      answer(2, {
        ...answerMeta,
        reasoning:
          "The user asked for returns, so read the saved backtest first.",
      }),
      question(3, "ask:b"),
      answer(4, { ...answerMeta, reply_to: "ask:b" }),
    ]);
    await openWorkspace(page);
    const withReasoning = page.locator("#entry-2 details.trail");
    const without = page.locator("#entry-4 details.trail");
    await expect(withReasoning.locator("> summary")).toContainText(
      "model reasoning",
    );
    await expect(without.locator("> summary")).not.toContainText("reasoning");
    await withReasoning.locator("> summary").click();
    await without.locator("> summary").click();
    await expect(withReasoning.locator("h3").first()).toHaveText(
      "Model reasoning",
    );
    await expect(withReasoning.locator("h3")).toHaveText([
      "Model reasoning",
      "What was done",
      "Tools used",
      "Document sources used",
      "Checks",
    ]);
    await expect(withReasoning.locator(".reasoning-text")).toHaveText(
      "The user asked for returns, so read the saved backtest first.",
    );
    // The label says whose words these are, and the recorded steps are
    // not passed off as thoughts.
    await expect(
      withReasoning.getByText("not checked against your records", {
        exact: false,
      }),
    ).toBeVisible();
    await expect(
      withReasoning.locator(".trail-steps").getByText("Researcher"),
    ).toBeVisible();
    await expect(without.locator(".reasoning-text")).toHaveCount(0);
    await expect(
      without.getByRole("heading", { name: "Model reasoning" }),
    ).toHaveCount(0);
  });

  test("citations open the trail and jump to their source", async ({
    page,
  }) => {
    await mockTimeline(page, [question(1), answer(2)]);
    await page.route("**/api/companion/evidence/report/r1", (route) =>
      route.fulfill({
        json: { id: "r1", result: { marker: "saved evidence" } },
      }),
    );
    await openWorkspace(page);
    const reply = page.locator("#entry-2");
    await expect(reply.locator("details.trail")).toHaveJSProperty(
      "open",
      false,
    );
    await reply.getByRole("link", { name: "Source 2", exact: true }).click();
    await expect(reply.locator("details.trail")).toHaveJSProperty("open", true);
    await expect(reply.locator("blockquote")).toBeInViewport();
    await reply.getByRole("link", { name: "Source 1", exact: true }).click();
    await expect(reply.locator("#source-2-0")).toHaveJSProperty("open", true);
  });

  test("a research result is an attachment that shows how it was produced", async ({
    page,
  }) => {
    await mockTimeline(page, [
      entry(
        1,
        "action",
        "Backtest completed.",
        { job_id: "j1", operation: "backtest" },
        "result:j1",
        6,
      ),
    ]);
    await page.route("**/api/jobs/j1", (route) =>
      route.fulfill({
        json: {
          id: "j1",
          operation: "backtest",
          status: "complete",
          progress: 1,
          message: "Complete",
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
          arguments: {
            dataset_id: "ds-1",
            initial_capital: 100000,
            benchmark: "SPY",
            nested: { a: 1 },
          },
          result: { marker: "saved result" },
          details: {},
        },
      }),
    );
    await openWorkspace(page);
    // The result is a shared attachment under the marmot's message: what ran,
    // and the recorded result that opens in place with the inputs it used.
    const card = page.locator("#entry-1");
    await expect(card.locator(".bubble-kind")).toHaveText("Research result");
    const attachment = card.locator(".attach.result");
    await expect(attachment.locator(".attach-title")).toHaveText("Backtest");
    await attachment.getByText("Inspect recorded result").click();
    const inputs = attachment.locator(".evidence-inputs");
    await expect(inputs).toContainText("Initial capital");
    await expect(inputs).toContainText("100000");
    await expect(inputs).toContainText("Benchmark");
    await expect(inputs).not.toContainText("nested");
  });
  test("an entry with nothing recorded has no trail to open", async ({
    page,
  }) => {
    await mockTimeline(page, [
      entry(1, "brief", "Closing brief: nothing to report.", {}, "b1", 3),
      entry(2, "assistant", "Hello.", {}, "a2", 2),
    ]);
    await openWorkspace(page);
    await expect(page.locator("#entry-1")).toBeVisible();
    await expect(page.locator("details.trail")).toHaveCount(0);
  });
});

test.describe("reasoning trail: a reply in progress", () => {
  test("unfolds the recorded steps with the marmot at work, not a spinner", async ({
    page,
  }) => {
    const job = runningChatJob({
      phase: "generating",
      steps: [
        { role: "Researcher", activity: "Wrote a search query" },
        { role: "Retrieval", activity: "Found 3 passages in your documents" },
      ],
      draft: "Since yesterday",
      retrieval_mode: "local_embeddings",
      source_count: 3,
    });
    await mockTimeline(page, [
      entry(
        1,
        "user",
        "What changed since yesterday?",
        { job_id: job.id },
        "ask:live",
        1,
      ),
    ]);
    await mockRunningJob(page, job);
    let cancelled = false;
    await page.route("**/api/jobs/" + job.id + "/cancel", (route) => {
      cancelled = true;
      return route.fulfill({ json: { ...job, status: "cancelled" } });
    });
    await openWorkspace(page);
    const live = page.locator(".streaming-reply");
    await expect(live).toBeVisible();
    // The marmot is "typing": three dots in its bubble, after your question.
    await expect(live.locator(".bubble.typing .typing-dots i")).toHaveCount(3);
    await expect(live.locator(".msg-avatar")).toBeVisible();
    expect(
      await page.evaluate(() => {
        const q = document.getElementById("entry-1")!;
        const r = document.querySelector(".streaming-reply")!;
        return Boolean(
          q.compareDocumentPosition(r) & Node.DOCUMENT_POSITION_FOLLOWING,
        );
      }),
    ).toBe(true);
    // The live steps are one touch away, from the line beneath the dots.
    const summary = live.locator("details.trail > summary");
    await expect(summary).toContainText("Writing the reply");
    // Two recorded steps and the one in progress.
    await expect(summary).toContainText("3 steps");
    await expect(live.locator("progress")).toBeHidden();
    await summary.click();
    const steps = live
      .getByRole("list", { name: "Steps so far" })
      .getByRole("listitem");
    await expect(steps).toHaveText([
      /Researcher\s*Wrote a search query/,
      /Retrieval\s*Found 3 passages in your documents/,
      /Now\s*Writing the reply/,
    ]);
    await expect(live.locator("[data-state='active']")).toHaveCount(1);
    await expect(
      live.getByText("Retrieval: local embeddings · 3 passages"),
    ).toBeVisible();
    await expect(
      live.getByRole("heading", { name: "Reply preview · checking sources" }),
    ).toBeVisible();
    await expect(live).toContainText("Since yesterday");
    // No model reasoning was supplied, so no such part is shown.
    await expect(
      live.getByRole("heading", { name: /Model reasoning/ }),
    ).toHaveCount(0);
    // The marmot is at work, and says so in words as well.
    await expect(page.locator(".mascot-card")).toHaveAttribute(
      "data-reason",
      "research",
    );
    await expect(live.locator("progress")).toBeVisible();
    await live.getByRole("button", { name: "Stop" }).click();
    await expect.poll(() => cancelled).toBe(true);
  });

  test("shows the model's reasoning so far when the job carries it", async ({
    page,
  }) => {
    const job = runningChatJob({
      phase: "generating",
      steps: [{ role: "Researcher", activity: "Wrote a search query" }],
      reasoning: "Two entries are newer than the last recap, so cite both.",
    });
    await mockTimeline(page, [
      entry(1, "user", "What changed?", { job_id: job.id }, "ask:live", 1),
    ]);
    await mockRunningJob(page, job);
    await openWorkspace(page);
    const live = page.locator(".streaming-reply");
    await live.locator("details.trail > summary").click();
    await expect(
      live.getByRole("heading", { name: "Model reasoning so far" }),
    ).toBeVisible();
    await expect(live.locator(".reasoning-text")).toHaveText(
      "Two entries are newer than the last recap, so cite both.",
    );
    // The recorded steps stay a separate list.
    await expect(
      live.getByRole("list", { name: "Steps so far" }),
    ).toContainText("Wrote a search query");
    await expect(
      live.getByRole("list", { name: "Steps so far" }),
    ).not.toContainText("Two entries");
  });

  test("a reply that failed offers a retry under its question", async ({
    page,
  }) => {
    const failed = {
      ...runningChatJob(),
      status: "failed",
      error: "The local model is not running.",
    };
    await mockTimeline(page, [
      entry(1, "user", "What changed?", { job_id: failed.id }, "ask:f", 1),
    ]);
    await page.route("**/api/jobs?include_results=false", (r) =>
      r.fulfill({ json: [failed] }),
    );
    const retried = page.waitForRequest((r) =>
      r.url().endsWith("/api/jobs/" + failed.id + "/retry"),
    );
    await page.route("**/api/jobs/" + failed.id + "/retry", (r) =>
      r.fulfill({ json: { ...failed, status: "running", error: null } }),
    );
    await openWorkspace(page);
    // It sits right under the message that was not answered.
    const notice = page.locator("#entry-1 .msg-status");
    await expect(notice).toContainText("The local model is not running.");
    await notice.getByRole("button", { name: "Retry" }).click();
    await retried;
  });
});

test.describe("safe rendering", () => {
  test("recorded text and model reasoning never become markup", async ({
    page,
  }) => {
    await mockTimeline(page, [
      question(1),
      entry(
        2,
        "assistant",
        'Safe **bold** <img src="x" onerror="window.__pwned = 2"> text [click](javascript:window.__pwned=3)\n\n<script>window.__pwned = 1</script>',
        {
          ...answerMeta,
          reasoning: '<img src=x onerror="window.__pwned=4"> literal markup',
          steps: [
            {
              role: "<b>Role</b>",
              activity: '<img src=x onerror="window.__pwned=5">',
            },
          ],
        },
        "reply:2",
        9,
      ),
    ]);
    await openWorkspace(page);
    const reply = page.locator("#entry-2");
    await expect(reply.locator(".bubble-body")).toContainText("Safe bold");
    await expect(reply.locator(".bubble-body strong")).toHaveText("bold");
    await reply.locator("details.trail > summary").click();
    await expect(reply.locator(".reasoning-text")).toContainText("<img src=x");
    await expect(reply.locator(".reasoning-text")).toContainText(
      "literal markup",
    );
    await expect(reply.locator(".trail-role").first()).toHaveText(
      "<b>Role</b>",
    );
    await expect(
      reply.locator(
        ".bubble-body img, .bubble-body script, .reasoning-text img, .trail-steps img, .trail-steps b",
      ),
    ).toHaveCount(0);
    await expect(page.locator("a[href^='javascript:' i]")).toHaveCount(0);
    expect(
      await page.evaluate(
        () => (window as unknown as Record<string, unknown>).__pwned,
      ),
    ).toBeUndefined();
  });
});

test.describe("phone layout", () => {
  test("top bar, content, ask bar and tabs sit in order without overlap", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await mockTimeline(page, [
      question(1),
      answer(2),
      entry(
        3,
        "watch",
        "**AMD** fell 3.4% from the previous close.",
        {},
        "w3",
        4,
      ),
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
    await openWorkspace(page);
    const nav = page.getByRole("navigation", {
      name: "Workspace",
      exact: true,
    });
    for (const name of ["Today", "Portfolio", "Tools", "Settings"] as const) {
      await goTo(page, name);
      expect(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= window.innerWidth,
        ),
        name + " scrolls sideways",
      ).toBeTruthy();
      const box = async (selector: string) =>
        (await page.locator(selector).first().boundingBox())!;
      const head = await box(".rail-head");
      const main = await box("main");
      const ask = await box(".ask-bar");
      const tabs = (await nav.boundingBox())!;
      expect(head.y, name + " top bar").toBeLessThan(2);
      expect(main.y, name + " content below the bar").toBeGreaterThanOrEqual(
        head.y + head.height - 1,
      );
      expect(ask.y, name + " ask bar below content").toBeGreaterThanOrEqual(
        main.y + main.height - 1,
      );
      expect(tabs.y, name + " tabs below the ask bar").toBeGreaterThanOrEqual(
        ask.y + ask.height - 1,
      );
      expect(
        tabs.y + tabs.height,
        name + " tabs at the bottom",
      ).toBeGreaterThan(844 - 3);
      // Tap targets are big enough.
      for (const link of await nav.getByRole("link").all()) {
        const b = (await link.boundingBox())!;
        expect(b.height).toBeGreaterThanOrEqual(44);
        expect(b.width).toBeGreaterThanOrEqual(44);
      }
      const send = (await page
        .getByRole("button", { name: "Send message" })
        .boundingBox())!;
      expect(Math.min(send.width, send.height)).toBeGreaterThanOrEqual(44);
      await expect(page.getByLabel("Message Quantara")).toBeInViewport();
    }
    // The thread reads like a messaging app: yours on the right, the marmot's
    // on the left beside its avatar, nothing wider than the screen.
    await goTo(page, "Today");
    const thread = (await page.locator(".thread-scroll").boundingBox())!;
    const mine = (await page
      .locator(".msg.you .bubble")
      .first()
      .boundingBox())!;
    const theirs = (await page
      .locator(".msg.marmot .bubble")
      .first()
      .boundingBox())!;
    const avatar = (await page
      .locator(".msg.marmot .marmot-avatar")
      .first()
      .boundingBox())!;
    expect(mine.x + mine.width, "yours sit at the right edge").toBeGreaterThan(
      390 - 24,
    );
    expect(mine.x).toBeGreaterThan(theirs.x);
    expect(
      theirs.x,
      "the marmot's start beside the avatar",
    ).toBeGreaterThanOrEqual(avatar.x + avatar.width);
    expect(avatar.x).toBeLessThan(24);
    for (const b of [mine, theirs])
      expect(b.width).toBeLessThanOrEqual(thread.width * 0.9);
    // Its status words are still there in the top bar.
    await expect(page.locator(".mascot-status")).toBeVisible();
    // The account menu opens fully on screen.
    await page.getByLabel("Account menu", { exact: true }).click();
    const panel = (await page.locator(".rail-account-panel").boundingBox())!;
    expect(panel.x).toBeGreaterThanOrEqual(0);
    expect(panel.x + panel.width).toBeLessThanOrEqual(390);
    expect(panel.y).toBeGreaterThanOrEqual(0);
    await page.screenshot({ path: "../runtime/redesign-phone-today.png" });
  });

  test("a long tool form and its result fit the phone", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await mockTimeline(page, []);
    await page.goto("/#tools/backtest");
    await expect(
      page.getByRole("region", { name: "Run a backtest", exact: true }),
    ).toBeVisible();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
    ).toBeTruthy();
    // Close, and the same width still holds on the settings forms.
    await page.goto("/#settings");
    await expect(
      page.getByRole("heading", { name: "Market watches" }),
    ).toBeVisible();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
    ).toBeTruthy();
  });
});

for (const theme of ["light", "dark"] as const) {
  test(`text contrast meets WCAG AA in the ${theme} theme`, async ({
    page,
  }) => {
    await page.addInitScript(
      (t) => localStorage.setItem("quantara-theme", t),
      theme,
    );
    await mockTimeline(page, [
      question(1),
      answer(2),
      entry(
        3,
        "watch",
        "**AMD** fell 3.4% from the previous close.",
        {},
        "w3",
        4,
      ),
    ]);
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
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    await expect(page.locator(".nav-badge")).toBeVisible();
    const pairs = await page.evaluate(() => {
      const background = (el: Element) => {
        for (let n: Element | null = el; n; n = n.parentElement) {
          const bg = getComputedStyle(n).backgroundColor;
          if (!/rgba?\(.*, 0\)$|transparent/.test(bg)) return bg;
        }
        return getComputedStyle(document.body).backgroundColor;
      };
      const selectors: Record<string, string> = {
        greeting: ".hello h1",
        "greeting line": ".hello-lead",
        "nav link": ".rail-nav a:not([aria-current])",
        "current nav link": ".rail-nav a[aria-current='page']",
        "marmot status": ".mascot-status",
        "their text": ".msg.marmot .bubble-body",
        "their caption": ".msg.marmot .bubble-kind",
        "your text": ".msg.you .bubble-body",
        "your bubble": ".msg.you .bubble",
        "day and time": ".stamp",
        "new marker": ".new-marker span",
        "trail summary": ".trail > summary small",
        chip: ".chip",
        "model status": ".rail-foot .model-status small",
        "account name": ".account-name strong",
        "composer text": ".composer textarea",
        badge: ".nav-badge",
      };
      return Object.entries(selectors).flatMap(([name, selector]) => {
        const el = document.querySelector(selector);
        if (!el) return [];
        return [{ name, fg: getComputedStyle(el).color, bg: background(el) }];
      });
    });
    expect(pairs.length).toBeGreaterThan(14);
    for (const p of pairs)
      expect(
        contrast(p.fg, p.bg),
        `${p.name}: ${p.fg} on ${p.bg}`,
      ).toBeGreaterThanOrEqual(4.5);
  });
}

test("the light theme is white with the pale tint kept for panels", async ({
  page,
}) => {
  await mockTimeline(page, settledTimeline());
  await openWorkspace(page);
  const colour = (selector: string) =>
    page
      .locator(selector)
      .first()
      .evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(await colour(".app")).toBe("rgb(255, 255, 255)");
  // Soft grey fills, not white, give panels and chips their shape.
  expect(await colour(".msg.marmot .bubble")).not.toBe("rgb(255, 255, 255)");
  expect(await colour(".rail-nav")).not.toBe("rgb(255, 255, 255)");
});

function settledTimeline() {
  return [question(1), answer(2, { reply_to: "ask:a" })];
}
