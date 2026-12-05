import { test, expect } from "./fixtures";
import type { Page } from "@playwright/test";

/**
 * The Bot surface against the real API (no mocks): a replay paper bot is
 * created with a risk gate, started, stepped, inspected and stopped, and every
 * figure on its card matches what the server recorded.
 */
const usd = (value: number) =>
  new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 2,
  }).format(value);

const metric = (card: ReturnType<Page["locator"]>, name: string) =>
  card
    .locator(".bot-metrics > div")
    .filter({
      has: card.page().locator("dt", { hasText: new RegExp("^" + name + "$") }),
    })
    .locator("dd");

type Account = {
  id: string;
  name: string;
  status: string;
  risk_policy?: Record<string, number>;
  config: { capital: number; risk_policy?: Record<string, number> };
  state: {
    cash: number;
    steps: number;
    fills: { symbol: string; side: string }[];
    equity: unknown[];
    holdings: Record<string, number>;
    decisions?: unknown[];
    risk?: { equity?: number; breaker_state?: string };
  };
  supervisor_verdicts?: {
    verdict: string;
    degraded: boolean;
    mode: string;
  }[];
};

type Report = {
  name: string;
  result: {
    dataset_id: string;
    strategy_id: string;
    baselines: Record<string, unknown>;
    overfitting: {
      trial_count_used: number;
      deflated_sharpe: { dsr: number | null };
    };
  };
};

async function account(page: Page, name: string): Promise<Account> {
  const list = (await (
    await page.request.get("/api/paper-accounts")
  ).json()) as Account[];
  const found = list.find((a) => a.name === name);
  expect(found, "the bot was saved on the server").toBeTruthy();
  return found!;
}

test("a replay paper bot runs under its risk gate from the Bot surface", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));

  // Real records: the demo fixture history and a fresh buy-and-hold strategy.
  const demo = await page.request.post("/api/demo", { data: {} });
  expect(demo.ok()).toBeTruthy();
  const { dataset_id } = (await demo.json()) as { dataset_id: string };
  const suffix = Date.now().toString(36);
  const created = await page.request.post("/api/strategies", {
    data: {
      name: "Bot e2e hold " + suffix,
      type: "buy_hold",
      symbols: ["AAPL", "MSFT"],
    },
  });
  expect(created.ok()).toBeTruthy();
  const strategy = (await created.json()) as { id: string };

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/#today");
  const nav = page.getByRole("navigation", { name: "Workspace", exact: true });
  // Bot sits between Today and Portfolio.
  await expect(nav.getByRole("link")).toHaveText([
    /^Today/,
    /^Bot/,
    /^Portfolio/,
    /^Tools/,
    /^Settings/,
  ]);
  await nav.getByRole("link", { name: /^Bot/ }).click();
  await expect(page).toHaveURL(/#bot$/);
  await expect(nav.getByRole("link", { name: /^Bot/ })).toHaveAttribute(
    "aria-current",
    "page",
  );
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Bot");
  await expect(page.getByText("Virtual paper trading only")).toBeVisible();

  // The form is open when there are no bots, and behind a toggle otherwise.
  const toggle = page.locator("details.bot-new > summary");
  if (await toggle.count()) await toggle.click();
  const form = page.locator("form.bot-form");
  const name = "Risk-gated bot " + suffix;
  await form.getByLabel("Name", { exact: true }).fill(name);
  await form
    .getByRole("combobox", { name: "Strategy", exact: true })
    .selectOption(strategy.id);
  await form
    .getByRole("combobox", { name: "Market history", exact: true })
    .selectOption(dataset_id);
  await form
    .getByRole("combobox", { name: "Mode", exact: true })
    .selectOption("replay");
  await expect(
    form.getByRole("combobox", { name: "Feed", exact: true }),
  ).toHaveCount(0);
  await form.getByLabel("Drawdown to reduce (%)").fill("5");
  await form.getByLabel("Drawdown to halt (%)").fill("10");
  await form.getByLabel("No-trade drift band (%)").fill("2");
  await form.getByRole("button", { name: "Create paper bot" }).click();

  const card = page
    .locator("article.bot-card")
    .filter({ has: page.getByRole("heading", { name, exact: true }) });
  await expect(card).toBeVisible();
  const saved = await account(page, name);
  expect(saved.risk_policy).toMatchObject({
    d_reduce: 0.05,
    d_halt: 0.1,
    rebalance_band: 0.02,
  });
  expect(saved.config.risk_policy).toMatchObject({ d_halt: 0.1 });
  const pills = card.getByRole("list", { name: "Bot state" });
  await expect(pills).toContainText("Created");
  await expect(pills).toContainText("Breaker: Normal");
  await expect(metric(card, "Bars processed")).toHaveText("0");
  await expect(metric(card, "Cash")).toHaveText(usd(saved.state.cash));

  await card.getByRole("button", { name: "Start", exact: true }).click();
  await expect(pills).toContainText("Running");
  await card.getByRole("button", { name: "Step 5 bars", exact: true }).click();
  await expect(metric(card, "Bars processed")).toHaveText("5", {
    timeout: 30000,
  });

  // Every figure on the card is the one the server recorded.
  const stepped = await account(page, name);
  expect(stepped.state.steps).toBe(5);
  expect(stepped.state.risk?.equity).toBeGreaterThan(0);
  await expect(metric(card, "Equity")).toHaveText(
    usd(stepped.state.risk!.equity!),
  );
  await expect(metric(card, "Cash")).toHaveText(usd(stepped.state.cash));
  await expect(metric(card, "Fills")).toHaveText(
    String(stepped.state.fills.length),
  );
  expect(stepped.state.fills.length).toBeGreaterThan(0);
  await expect(metric(card, "Breaker drawdown")).toHaveText(/%$/);

  // The decision trace opens and lists what the gate recorded, newest first.
  const trace = card.locator("details.bot-trace");
  await trace.locator("summary").click();
  await expect(trace).toHaveAttribute("open", "");
  const decisions = stepped.state.decisions ?? [];
  if (decisions.length) {
    await expect(trace.locator(".bot-trace-list > li")).toHaveCount(
      decisions.length,
    );
  } else {
    await expect(trace).toContainText("No risk interventions recorded yet");
  }

  // Twenty-five more bars draw a real curve, plotted from the recorded state.
  const views = card.getByRole("tablist", { name: "Bot views" });
  await expect(views.getByRole("tab")).toHaveText([
    "Live & charts",
    "Baselines",
    "Supervisor",
  ]);
  await expect(
    views.getByRole("tab", { name: "Live & charts" }),
  ).toHaveAttribute("aria-selected", "true");
  await card.getByRole("button", { name: "Step 25 bars", exact: true }).click();
  await expect(metric(card, "Bars processed")).toHaveText("30", {
    timeout: 30000,
  });
  const live = await account(page, name);
  expect(live.state.steps).toBe(30);
  await expect(metric(card, "Fills")).toHaveText(
    String(live.state.fills.length),
  );
  const story = card.locator(".bot-story");
  await expect(story).toContainText(
    "vs " + usd(live.config.capital) + " starting capital.",
  );
  await expect(story).toContainText("Last trade: ");
  // The curve is the recorded one: the starting point plus one point per bar.
  const points = live.state.equity.length;
  expect(points).toBeGreaterThanOrEqual(30);
  const valueChart = new RegExp(
    "^Equity across " + points + " recorded points",
  );
  await expect(card.getByRole("img", { name: valueChart })).toBeVisible();
  await card.getByLabel("Show cash").check();
  await expect(
    card.getByRole("img", {
      name: new RegExp("^Equity and cash across " + points + " recorded points"),
    }),
  ).toBeVisible();
  await card.getByLabel("Show cash").uncheck();
  await card.getByRole("radio", { name: "Drawdown (%)", exact: true }).click();
  await expect(
    card.getByRole("img", {
      name: new RegExp(
        "^Drawdown from the running peak across " +
          points +
          " recorded points.*reduce at -5%.*halt at -10%",
      ),
    }),
  ).toBeVisible();
  await expect(card.locator("svg text", { hasText: "Reduce -5%" })).toBeVisible();
  await expect(card.locator("svg text", { hasText: "Halt -10%" })).toBeVisible();
  await card
    .getByRole("radio", { name: "Portfolio value ($)", exact: true })
    .click();
  await expect(card.getByRole("img", { name: valueChart })).toBeVisible();
  await expect(
    card.getByRole("img", { name: "Current allocation", exact: true }),
  ).toBeVisible();
  const allocation = card.getByRole("list", { name: "Allocation detail" });
  await expect(allocation).toContainText("Cash");
  for (const [symbol, shares] of Object.entries(live.state.holdings))
    if (shares > 1e-9) await expect(allocation).toContainText(symbol);
  await expect(
    card.getByRole("heading", { name: "Recent trades", exact: true }),
  ).toBeVisible();
  const trades = card.locator(".bot-fills > li");
  await expect(trades).toHaveCount(Math.min(6, live.state.fills.length));
  const newest = live.state.fills.at(-1)!;
  await expect(trades.first()).toContainText(newest.symbol);
  await expect(trades.first().locator(".bot-side")).toHaveText(
    newest.side === "sell" ? "Sell" : "Buy",
  );

  // Baselines: a costed evaluation against the real API, shown as recorded.
  await views.getByRole("tab", { name: "Baselines" }).click();
  await card
    .getByRole("button", { name: "Evaluate vs baselines", exact: true })
    .click();
  const comparison = card.getByRole("img", { name: /^Net Sharpe after costs/ });
  await expect(comparison).toBeVisible({ timeout: 90000 });
  await expect(
    comparison.locator("text", { hasText: "Your strategy" }),
  ).toBeVisible();
  const reports = (await (
    await page.request.get("/api/reports")
  ).json()) as Report[];
  const evaluation = reports.find(
    (r) =>
      r.name === "bot_eval" &&
      r.result.strategy_id === strategy.id &&
      r.result.dataset_id === dataset_id,
  );
  expect(evaluation, "the evaluation was recorded as a report").toBeTruthy();
  const score = (label: string) =>
    card
      .locator(".bot-score > div")
      .filter({
        has: page.locator("dt", { hasText: new RegExp("^" + label + "$") }),
      })
      .locator("dd");
  const { overfitting, baselines } = evaluation!.result;
  await expect(score("Trials counted")).toHaveText(
    String(overfitting.trial_count_used),
  );
  const dsr = overfitting.deflated_sharpe.dsr;
  await expect(score("Deflated Sharpe")).toHaveText(
    dsr === null ? "Insufficient sample" : dsr.toFixed(2),
  );
  await expect(
    card.getByRole("region", { name: "Baseline figures" }).locator("tbody tr"),
  ).toHaveCount(1 + Object.keys(baselines).length);

  // Supervisor: with the model offline, the deterministic fallback is logged.
  await views.getByRole("tab", { name: "Supervisor" }).click();
  await expect(card.locator(".bot-story").last()).toContainText(
    "Shadow mode — observes and logs verdicts without touching orders.",
  );
  await card
    .getByRole("button", { name: "Ask Qwen supervisor", exact: true })
    .click();
  const verdicts = card.locator(".bot-verdicts > li");
  await expect(verdicts).toHaveCount(1, { timeout: 60000 });
  const reviewed = await account(page, name);
  expect(reviewed.supervisor_verdicts).toHaveLength(1);
  const verdict = reviewed.supervisor_verdicts![0];
  expect(verdict.degraded).toBe(true);
  expect(verdict.mode).toBe("shadow");
  await expect(verdicts.first().locator(".bot-verdict")).toHaveText(
    { approve: "Approve", hold: "Hold", reduce: "Reduce" }[verdict.verdict]!,
  );
  await expect(verdicts.first()).toContainText("Offline fallback");
  await expect(verdicts.first()).toContainText("Shadow");
  // One review starts the cooldown, so the button waits instead of skipping.
  await expect(
    card.getByRole("button", { name: "Ask Qwen supervisor", exact: true }),
  ).toBeDisabled();
  await views.getByRole("tab", { name: "Live & charts" }).click();
  await card.getByRole("button", { name: "Pause", exact: true }).click();
  await expect(pills).toContainText("Paused");
  await expect(
    card.getByRole("button", { name: "Step 5 bars", exact: true }),
  ).toHaveCount(0);
  await card.getByRole("button", { name: "Resume", exact: true }).click();
  await expect(pills).toContainText("Running");
  await card.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(pills).toContainText("Stopped");
  await expect(card.getByRole("button")).toHaveCount(0);
  expect((await account(page, name)).status).toBe("stopped");
  expect(errors).toEqual([]);
});

/** Rules, small text and horizontal overflow on the page as it is now. */
async function softProblems(page: Page) {
  return page.evaluate(() => {
    const found: string[] = [];
    const visible = (colour: string) => {
      const m = colour.match(/rgba?\(([^)]+)\)/);
      if (!m) return false;
      const parts = m[1].split(/[ ,/]+/).map(Number);
      return parts.length < 4 || parts[3] > 0.02;
    };
    for (const el of Array.from(document.querySelectorAll("body *"))) {
      const box = el.getBoundingClientRect();
      if (box.width === 0 || box.height === 0) continue;
      if (el.closest(".sr-only, script, style, svg")) continue;
      const style = getComputedStyle(el);
      const own = Array.from(el.childNodes).some(
        (n) => n.nodeType === 3 && (n.textContent ?? "").trim().length > 0,
      );
      if (own && parseFloat(style.fontSize) < 13)
        found.push("small " + el.tagName + " " + style.fontSize);
      if (box.width < 160 || el.closest("input, select, textarea, button, summary"))
        continue;
      if (el.tagName === "HR") found.push("hr");
      for (const side of ["Top", "Bottom"] as const) {
        const w = parseFloat(
          style[("border" + side + "Width") as "borderTopWidth"],
        );
        const kind = style[("border" + side + "Style") as "borderTopStyle"];
        const colour = style[("border" + side + "Color") as "borderTopColor"];
        if (w > 0 && kind !== "none" && visible(colour))
          found.push("rule " + el.tagName + "." + el.className + " " + side);
      }
    }
    if (document.documentElement.scrollWidth > window.innerWidth)
      found.push("horizontal overflow");
    return found;
  });
}

test("the Bot surface stays soft and readable, on a phone too", async ({
  page,
}) => {
  for (const theme of ["light", "dark"] as const) {
    await page.addInitScript(
      (t) => localStorage.setItem("quantara-theme", t),
      theme,
    );
    for (const width of [1280, 375]) {
      await page.setViewportSize({ width, height: 860 });
      await page.goto("/#bot");
      await expect(page.getByRole("heading", { level: 1 })).toHaveText("Bot");
      await page.waitForTimeout(400);
      expect(await softProblems(page), `${theme} at ${width}px`).toEqual([]);
      // Every view of a bot card holds to the same rules.
      const card = page.locator("article.bot-card").first();
      if (await card.count()) {
        for (const view of ["Baselines", "Supervisor", "Live & charts"]) {
          await card.getByRole("tab", { name: view, exact: true }).click();
          await page.waitForTimeout(300);
          expect(
            await softProblems(page),
            `${view} view, ${theme} at ${width}px`,
          ).toEqual([]);
        }
      }
    }
  }
  // The phone's bottom bar holds all five entries without clipping a label.
  const nav = page.getByRole("navigation", { name: "Workspace", exact: true });
  const labels = await nav.locator(".nav-label").evaluateAll((els) =>
    els.map((el) => ({
      clipped:
        el.getBoundingClientRect().width >
        el.parentElement!.getBoundingClientRect().width - 2,
      size: parseFloat(getComputedStyle(el).fontSize),
      right: el.getBoundingClientRect().right,
    })),
  );
  expect(labels).toHaveLength(5);
  for (const l of labels) {
    expect(l.clipped).toBe(false);
    expect(l.size).toBeGreaterThanOrEqual(13);
    expect(l.right).toBeLessThanOrEqual(375);
  }
});
