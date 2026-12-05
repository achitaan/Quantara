import { test, expect } from "./fixtures";
import type { Locator, Page } from "@playwright/test";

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

const exact = (s: string) =>
  new RegExp("^" + s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "$");
/** A fraction as the chart prints it: two decimals, never "-0.00%". */
const pct = (value: number) => {
  const p = value * 100;
  return (Math.abs(p) < 0.005 ? 0 : p).toFixed(2) + "%";
};
/** The printed percentage is the recorded fraction, to its two decimals. */
const expectPercent = (printed: string | null, value: number) => {
  expect(printed ?? "").toMatch(/^-?\d+\.\d{2}%$/);
  expect(Math.abs(parseFloat(printed!) - value * 100)).toBeLessThan(0.0051);
};
const regimeNames: Record<string, string> = {
  normal: "Normal",
  reduce: "Reduced",
  halt: "Halted",
};

type Account = {
  id: string;
  name: string;
  status: string;
  risk_policy?: Record<string, number>;
  config: { capital: number; cash_yield?: number; risk_policy?: Record<string, number> };
  state: {
    cash: number;
    steps: number;
    last_timestamp?: string | null;
    fills: {
      symbol: string;
      side: string;
      timestamp: string;
      quantity: number;
      price: number;
      commission: number;
      slippage_cost: number;
    }[];
    equity: { timestamp: string; equity: number; cash: number }[];
    holdings: Record<string, number>;
    decisions?: {
      action: string;
      timestamp: string;
      from?: string;
      to?: string;
      breaker_hwm?: number;
      bar_timestamp?: string;
    }[];
    risk?: { equity?: number; breaker_state?: string; drawdown?: number };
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
  // Eighty replayed bars and a costed evaluation take a few minutes.
  test.setTimeout(360000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  // The chart reads the saved market history through the real API.
  const marketReads: string[] = [];
  page.on("response", (r) => {
    if (r.request().method() === "GET" && /\/api\/market\/[^/?]+$/.test(new URL(r.url()).pathname))
      marketReads.push(new URL(r.url()).pathname + " " + r.status());
  });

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
  // Balanced is the default risk gate; each preset fills every field.
  const presets = form.getByRole("radiogroup", { name: "Risk gate preset" });
  const preset = (n: string) => presets.getByRole("radio", { name: n, exact: true });
  const risk = async (values: string[]) => {
    for (const [title, v] of [
      ["Max position (% of equity)", "50"],
      ["Drawdown to reduce (%)", values[0]],
      ["Drawdown to halt (%)", values[1]],
      ["Daily loss limit (%)", values[2]],
      ["No-trade drift band (%)", values[3]],
    ])
      await expect(form.getByLabel(title, { exact: true })).toHaveValue(v);
  };
  await expect(preset("Balanced")).toHaveAttribute("aria-checked", "true");
  await expect(preset("Band only")).toHaveAttribute("aria-checked", "false");
  await expect(preset("Tight")).toHaveAttribute("aria-checked", "false");
  await risk(["10", "20", "5", "2"]);
  await preset("Band only").click();
  await expect(preset("Band only")).toHaveAttribute("aria-checked", "true");
  await expect(preset("Balanced")).toHaveAttribute("aria-checked", "false");
  await risk(["40", "60", "25", "2"]);
  await preset("Tight").click();
  await expect(preset("Tight")).toHaveAttribute("aria-checked", "true");
  await risk(["5", "10", "3", "2"]);
  // Typing over any field leaves the presets unselected, and a preset restores it.
  const noPreset = async () => {
    for (const n of ["Balanced", "Band only", "Tight"])
      await expect(preset(n)).toHaveAttribute("aria-checked", "false");
  };
  await form.getByLabel("Drawdown to halt (%)").fill("12");
  await noPreset();
  await preset("Tight").click();
  await expect(preset("Tight")).toHaveAttribute("aria-checked", "true");
  await risk(["5", "10", "3", "2"]);
  // Idle cash yield is optional and starts at zero.
  await expect(form.getByLabel("Idle cash yield (% / yr)")).toHaveValue("0");

  // A reduce limit at or above the halt limit is refused before anything is sent.
  const posts: string[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && new URL(r.url()).pathname === "/api/paper-accounts")
      posts.push(r.url());
  });
  await form.getByLabel("Drawdown to reduce (%)").fill("15");
  await noPreset();
  await form.getByRole("button", { name: "Create paper bot" }).click();
  await expect(form.getByRole("alert")).toHaveText(
    "Drawdown to reduce must be smaller than drawdown to halt.",
  );
  expect(posts).toEqual([]);
  await preset("Tight").click();
  await risk(["5", "10", "3", "2"]);

  const createRequest = page.waitForRequest(
    (r) =>
      r.method() === "POST" && new URL(r.url()).pathname === "/api/paper-accounts",
  );
  await form.getByRole("button", { name: "Create paper bot" }).click();
  // A zero yield is left out of the request, so a plain account is unchanged.
  const sent = (await createRequest).postDataJSON() as {
    config: Record<string, unknown>;
  };
  expect(sent.config).not.toHaveProperty("cash_yield");
  expect(sent.config.risk_policy).toMatchObject({ d_reduce: 0.05, d_halt: 0.1 });

  const card = page
    .locator("article.bot-card")
    .filter({ has: page.getByRole("heading", { name, exact: true }) });
  await expect(card).toBeVisible();
  const saved = await account(page, name);
  expect(saved.risk_policy).toMatchObject({
    d_reduce: 0.05,
    d_halt: 0.1,
    rebalance_band: 0.02,
    daily_loss_limit: 0.03,
  });
  expect(saved.config.risk_policy).toMatchObject({ d_halt: 0.1 });
  expect(saved.config.cash_yield ?? 0).toBe(0);
  await expect(form.getByRole("alert")).toHaveCount(0);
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
  const at30 = await account(page, name);
  expect(at30.state.steps).toBe(30);
  await expect(metric(card, "Fills")).toHaveText(
    String(at30.state.fills.length),
  );
  const story = card.locator(".bot-story");
  await expect(story).toContainText(
    "vs " + usd(at30.config.capital) + " starting capital.",
  );
  await expect(story).toContainText("Last trade: ");
  // Fifty more bars give the chart more than 60 points to window.
  for (const total of ["55", "80"]) {
    await card.getByRole("button", { name: "Step 25 bars", exact: true }).click();
    await expect(metric(card, "Bars processed")).toHaveText(total, {
      timeout: 60000,
    });
  }
  const live = await account(page, name);
  expect(live.state.steps).toBe(80);
  await expect(metric(card, "Fills")).toHaveText(
    String(live.state.fills.length),
  );
  // The curve is the recorded one: one point per processed bar.
  const points = live.state.equity.length;
  expect(points).toBeGreaterThan(60);
  const chart = card.locator(".bot-chart");
  const plot = chart.locator(".bot-plot svg");
  const valueChart = new RegExp(
    "^Equity across " + points + " recorded points",
  );
  // Three synchronized panels at once: equity, breaker drawdown against the
  // breaker limits, and exposure.
  await expect(
    card.getByRole("img", {
      name: new RegExp(
        "^Equity across " +
          points +
          " recorded points.*breaker drawdown from peak, deepest .*reduce at -5%.*halt at -10%.*lower panel Exposure",
      ),
    }),
  ).toBeVisible();
  for (const label of [
    "Breaker drawdown from peak",
    "Reduce -5%",
    "Halt -10%",
    "Exposure (% invested)",
  ])
    await expect(plot.locator("text", { hasText: label })).toBeVisible();

  // What the server recorded, re-expressed the way the chart must show it.
  const equity = live.state.equity.map((p) => p.equity);
  const barOf = (stamp: string) =>
    live.state.equity.findIndex((p) => Date.parse(p.timestamp) === Date.parse(stamp));
  const recorded = live.state.decisions ?? [];
  expect(
    recorded.some((d) => d.action === "reset_breaker"),
    "this bot was never reset, so its breaker peak is the running peak",
  ).toBe(false);
  let runningPeak = -Infinity;
  const breakerDd = equity.map((e) => e / (runningPeak = Math.max(runningPeak, e)) - 1);
  const deepest = Math.min(...breakerDd);

  // The deepest trough is labelled with its recorded value.
  await expect(plot.locator(".bot-trough text")).toHaveText("Max " + pct(deepest));

  // Risk-regime bands replay the recorded breaker transitions bar by bar.
  const transitions = recorded.filter((d) => d.action === "transition");
  expect(
    transitions.some((d) => d.to !== "normal"),
    "the 5% gate trips on the seeded fixture history",
  ).toBe(true);
  let regimeNow = transitions[0]?.from ?? "normal";
  const spans = { reduce: 0, halt: 0 } as Record<string, number>;
  for (let i = 0, k = 0, prev = "normal"; i < points; i++) {
    while (k < transitions.length && barOf(transitions[k].timestamp) <= i)
      regimeNow = transitions[k++].to!;
    if (regimeNow !== "normal" && regimeNow !== prev) spans[regimeNow] += 1;
    prev = regimeNow;
  }
  // Each span is shaded across all three panels.
  await expect(plot.locator(".bot-band.reduce")).toHaveCount(spans.reduce * 3);
  await expect(plot.locator(".bot-band.halt")).toHaveCount(spans.halt * 3);
  // One risk marker per bar with a recorded risk-gate intervention.
  const riskBars = new Set(
    recorded
      .filter((d) =>
        [
          "transition",
          "flatten",
          "cancel_buys",
          "gate_modified",
          "gate_skip",
          "stale_block",
          "reset_breaker",
        ].includes(d.action),
      )
      .map((d) => barOf(d.timestamp)),
  );
  expect(riskBars.size, "the gate recorded interventions").toBeGreaterThan(0);
  expect(riskBars.has(-1), "every intervention sits on a recorded bar").toBe(false);
  await expect(plot.locator(".bot-mark-risk")).toHaveCount(riskBars.size);

  // The readout shows the recorded figures for the inspected bar.
  const readout = chart.locator(".bot-readout");
  const head = readout.locator(".bot-readout-head");
  const field = (name: string) =>
    readout
      .locator("dl > div")
      .filter({ has: page.locator("dt", { hasText: exact(name) }) })
      .locator("dd");
  const lastPoint = live.state.equity.at(-1)!;
  await expect(head).toContainText(`Bar ${points} of ${points}`);
  await expect(field("Equity")).toHaveText(usd(lastPoint.equity));
  await expect(field("Invested / Cash")).toContainText(
    usd(lastPoint.cash) + " cash",
  );
  const costs = live.state.fills.reduce(
    (sum, f) => sum + f.commission + f.slippage_cost,
    0,
  );
  await expect(field("Cum. costs")).toHaveText(usd(costs));
  await expect(field("Regime")).toHaveText(
    regimeNames[live.state.risk?.breaker_state ?? "normal"],
  );
  // The plotted breaker drawdown is the server's `risk.drawdown`.
  expectPercent(await field("Breaker drawdown").textContent(), -live.state.risk!.drawdown!);
  await expect(field("Lifetime drawdown")).toHaveCount(0);
  // The benchmark comes from the saved history, read through the real API,
  // and is named as rescaled so it cannot pass for SPY's share price.
  await expect(field("SPY (same start)")).toHaveText(/^\$/, { timeout: 15000 });
  await expect(field("Spread vs SPY")).toHaveText(/%$/);
  expect(marketReads).toContain("/api/market/" + dataset_id + " 200");
  const key = chart.getByRole("list", { name: "Chart key" });
  await expect(key).toContainText("SPY (same start)");
  await expect(key).toContainText("Peak (HWM)");
  await expect(key).toContainText("Reduce / Halt band");
  await expect(plot.locator(".bot-bench-line")).toHaveCount(1);
  await chart.getByLabel("Benchmark", { exact: true }).uncheck();
  await expect(plot.locator(".bot-bench-line")).toHaveCount(0);
  await expect(key).not.toContainText("SPY (same start)");
  await chart.getByLabel("Benchmark", { exact: true }).check();
  await expect(plot.locator(".bot-bench-line")).toHaveCount(1);

  // Hovering the plot moves the crosshair readout to an earlier bar.
  const box = (await plot.boundingBox())!;
  await plot.hover({ position: { x: box.width * 0.4, y: 60 } });
  await expect(head).not.toContainText(`Bar ${points} of ${points}`);
  const hovered = Number(
    ((await head.textContent()) ?? "").match(/Bar (\d+) of/)?.[1] ?? NaN,
  );
  expect(hovered).toBeGreaterThan(1);
  expect(hovered).toBeLessThan(points);
  await expect(field("Equity")).toHaveText(usd(equity[hovered - 1]));
  expectPercent(await field("Breaker drawdown").textContent(), breakerDd[hovered - 1]);

  // Trade markers sit on the bars that filled; the scrubber inspects one.
  expect(await plot.locator(".bot-mark-buy").count()).toBeGreaterThan(0);
  await chart.getByLabel("Markers", { exact: true }).uncheck();
  await expect(plot.locator(".bot-mark-buy")).toHaveCount(0);
  await expect(plot.locator(".bot-mark-risk")).toHaveCount(0);
  await chart.getByLabel("Markers", { exact: true }).check();
  const firstFill = live.state.fills[0];
  const fillBar = barOf(firstFill.timestamp);
  expect(fillBar, "the fill sits on a recorded bar").toBeGreaterThanOrEqual(0);
  await chart.getByRole("slider", { name: "Inspect bar on chart" }).focus();
  await page.keyboard.press("Home");
  for (let i = 0; i < fillBar; i++) await page.keyboard.press("ArrowRight");
  await expect(head).toContainText(`Bar ${fillBar + 1} of ${points}`);
  const amount = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
  await expect(readout.getByRole("list", { name: "On this bar" })).toContainText(
    (firstFill.side === "sell" ? "Sold " : "Bought ") +
      amount.format(firstFill.quantity) +
      " " +
      firstFill.symbol +
      " @ " +
      usd(firstFill.price),
  );

  // Scale, cash overlay, window and lower panel all redraw from the record.
  await chart.getByRole("radio", { name: "Return (%)", exact: true }).click();
  await expect(
    card.getByRole("img", {
      name: new RegExp("^Return vs start across " + points + " recorded points"),
    }),
  ).toBeVisible();
  await expect(chart.getByLabel("Cash", { exact: true })).toBeDisabled();
  await chart.getByRole("radio", { name: "Dollars ($)", exact: true }).click();
  await expect(card.getByRole("img", { name: valueChart })).toBeVisible();
  // Cash starts hidden so the equity curve keeps its zoom.
  await expect(chart.getByLabel("Cash", { exact: true })).not.toBeChecked();
  await chart.getByLabel("Cash", { exact: true }).check();
  await expect(
    card.getByRole("img", {
      name: new RegExp("^Equity and cash across " + points + " recorded points"),
    }),
  ).toBeVisible();
  await chart.getByLabel("Cash", { exact: true }).uncheck();
  for (const size of [60, 20]) {
    await chart.getByRole("radio", { name: "Last " + size, exact: true }).click();
    await expect(
      card.getByRole("img", {
        name: new RegExp("^Equity across " + size + " recorded points"),
      }),
    ).toBeVisible();
    await expect(chart.locator(".bot-chart-summary")).toContainText(
      size + " bars · " + live.state.equity[points - size].timestamp.slice(0, 10),
    );
  }
  await chart.getByRole("radio", { name: "All", exact: true }).click();
  await expect(card.getByRole("img", { name: valueChart })).toBeVisible();
  await expect(chart.locator(".bot-chart-summary")).toContainText(points + " bars");
  await chart.getByRole("radio", { name: "Bar return %", exact: true }).click();
  await expect(plot.locator("text", { hasText: "Bar return (%)" })).toBeVisible();
  await expect(
    card.getByRole("img", { name: /lower panel Bar return \(%\)$/ }),
  ).toBeVisible();
  await chart.getByRole("radio", { name: "Costs ($)", exact: true }).click();
  await expect(
    plot.locator("text", { hasText: "Cumulative costs ($)" }),
  ).toBeVisible();
  await chart.getByRole("radio", { name: "Exposure %", exact: true }).click();
  await expect(
    plot.locator("text", { hasText: "Exposure (% invested)" }),
  ).toBeVisible();

  // A traded symbol's own chart: its saved closes and the recorded fill prices.
  const scope = chart.getByRole("radiogroup", { name: "Chart scope" });
  await expect(scope.getByRole("radio")).toHaveText(["Portfolio", "AAPL", "MSFT"]);
  await scope.getByRole("radio", { name: "AAPL", exact: true }).click();
  const aapl = live.state.fills.filter((f) => f.symbol === "AAPL");
  const aaplBuys = aapl.filter((f) => f.side === "buy").length;
  const aaplSells = aapl.length - aaplBuys;
  await expect(
    card.getByRole("img", {
      name: new RegExp(
        `^AAPL close price across \\d+ bars, with ${aaplBuys} buy and ${aaplSells} sell fills at recorded prices`,
      ),
    }),
  ).toBeVisible();
  await expect(plot.locator(".bot-mark-buy")).toHaveCount(aaplBuys);
  await expect(plot.locator(".bot-mark-sell")).toHaveCount(aaplSells);
  await expect(plot.locator("text", { hasText: "Volume" })).toBeVisible();
  await expect(field("Close")).toHaveText(/^\$/);
  // The average-entry line is drawn exactly when AAPL is still held.
  await expect(plot.locator(".bot-avg-entry")).toHaveCount(
    (live.state.holdings.AAPL ?? 0) > 1e-9 ? 1 : 0,
  );
  await scope.getByRole("radio", { name: "Portfolio", exact: true }).click();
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
      // A fresh load each time, so the theme and width really apply.
      await page.goto("about:blank");
      await page.goto("/#bot");
      await expect(page.getByRole("heading", { level: 1 })).toHaveText("Bot");
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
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
        // The detailed chart's other panels and a symbol's own chart too.
        const chart = card.locator(".bot-chart");
        if (await chart.getByRole("radio", { name: "Costs ($)" }).count()) {
          await chart.getByLabel("Cash", { exact: true }).check();
          for (const lower of ["Bar return %", "Costs ($)", "Exposure %"]) {
            await chart.getByRole("radio", { name: lower, exact: true }).click();
            await page.waitForTimeout(150);
            expect(
              await softProblems(page),
              `${lower} panel, ${theme} at ${width}px`,
            ).toEqual([]);
          }
          await chart.getByLabel("Cash", { exact: true }).uncheck();
          const scope = chart.getByRole("radiogroup", { name: "Chart scope" });
          if (await scope.count()) {
            await scope.getByRole("radio").nth(1).click();
            await page.waitForTimeout(150);
            expect(
              await softProblems(page),
              `symbol chart, ${theme} at ${width}px`,
            ).toEqual([]);
            await scope.getByRole("radio", { name: "Portfolio", exact: true }).click();
          }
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

/** Visible words inside `scope` below WCAG AA contrast against what is behind them. */
async function contrastProblems(scope: Locator) {
  return scope.evaluate((root) => {
    const parse = (c: string) => {
      const m = c.match(/rgba?\(([^)]+)\)/);
      if (!m) return [0, 0, 0, 0];
      const p = m[1].split(/[ ,/]+/).map(Number);
      return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
    };
    const over = (top: number[], under: number[]) => {
      const a = top[3];
      return [0, 1, 2].map((i) => top[i] * a + under[i] * (1 - a)).concat(1);
    };
    const lum = (c: number[]) => {
      const f = (v: number) => {
        const s = v / 255;
        return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
      };
      return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]);
    };
    const behind = (el: Element) => {
      const stack: number[][] = [];
      for (let n: Element | null = el; n; n = n.parentElement) {
        const bg = parse(getComputedStyle(n).backgroundColor);
        if (bg[3] > 0) stack.push(bg);
        if (bg[3] === 1) break;
      }
      let out = parse(getComputedStyle(document.body).backgroundColor);
      if (out[3] === 0) out = [255, 255, 255, 1];
      for (const layer of stack.reverse()) out = over(layer, out);
      return out;
    };
    const bad: string[] = [];
    let checked = 0;
    for (const el of [root, ...Array.from(root.querySelectorAll("*"))]) {
      if (el.closest(".sr-only, script, style, svg, [disabled], [aria-disabled='true']"))
        continue;
      const own = Array.from(el.childNodes).some(
        (n) => n.nodeType === 3 && (n.textContent ?? "").trim().length > 0,
      );
      const rect = el.getBoundingClientRect();
      if (!own || rect.width === 0 || rect.height === 0) continue;
      const style = getComputedStyle(el);
      let opacity = 1;
      for (let n: Element | null = el; n; n = n.parentElement)
        opacity *= parseFloat(getComputedStyle(n).opacity);
      const color = parse(style.color);
      const back = behind(el);
      const fore = over([color[0], color[1], color[2], color[3] * opacity], back);
      const ratio =
        (Math.max(lum(fore), lum(back)) + 0.05) /
        (Math.min(lum(fore), lum(back)) + 0.05);
      const size = parseFloat(style.fontSize);
      const bold = parseInt(style.fontWeight, 10) >= 700;
      const need = size >= 24 || (size >= 18.66 && bold) ? 3 : 4.5;
      checked += 1;
      if (ratio < need)
        bad.push(
          `${el.tagName.toLowerCase()}.${String(el.className).split(" ")[0]} ${ratio.toFixed(2)} "${(el.textContent ?? "").trim().slice(0, 30)}"`,
        );
    }
    return { bad, checked };
  });
}

test("every word on a populated bot card has AA contrast, light and dark", async ({
  page,
}) => {
  test.setTimeout(180000);
  // The bot the first test ran: 80 bars, fills, gate decisions, a baseline
  // report and a supervisor verdict.
  const list = (await (
    await page.request.get("/api/paper-accounts")
  ).json()) as Account[];
  const bot = list.find((a) => a.name.startsWith("Risk-gated bot "));
  expect(bot, "the first test's bot is on the server").toBeTruthy();
  const barOf = (stamp: string) =>
    bot!.state.equity.findIndex((p) => Date.parse(p.timestamp) === Date.parse(stamp));
  const inspect = [
    barOf(bot!.state.fills.find((f) => f.side === "buy")!.timestamp),
    barOf(bot!.state.fills.find((f) => f.side === "sell")!.timestamp),
    barOf((bot!.state.decisions ?? [])[0]!.timestamp),
  ];
  expect(inspect.every((i) => i >= 0)).toBe(true);

  for (const theme of ["light", "dark"] as const) {
    await page.addInitScript(
      (t) => localStorage.setItem("quantara-theme", t),
      theme,
    );
    await page.setViewportSize({ width: 1280, height: 900 });
    // A fresh load, so the theme applies and the card opens on its live view.
    await page.goto("about:blank");
    await page.goto("/#bot");
    const card = page
      .locator("article.bot-card")
      .filter({ has: page.getByRole("heading", { name: bot!.name, exact: true }) });
    await expect(card).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    const chart = card.locator(".bot-chart");
    const readout = chart.locator(".bot-readout");
    await expect(readout).toContainText("SPY (same start)", { timeout: 15000 });
    const check = async (what: string) => {
      // Measure settled colours, not a tab or pill halfway through its transition.
      await card.evaluate((el) =>
        Promise.all(
          el
            .getAnimations({ subtree: true })
            .filter((a) => a.effect?.getTiming().iterations !== Infinity)
            .map((a) => a.finished.catch(() => undefined)),
        ),
      );
      const { bad, checked } = await contrastProblems(card);
      expect(checked, `${what} has text to check (${theme})`).toBeGreaterThan(20);
      expect(bad, `${what} (${theme})`).toEqual([]);
    };
    await check("live view");
    // Bars with a buy, a sell and a risk decision colour their event rows.
    for (const bar of inspect) {
      await chart.getByRole("slider", { name: "Inspect bar on chart" }).focus();
      await page.keyboard.press("Home");
      for (let i = 0; i < bar; i++) await page.keyboard.press("ArrowRight");
      await expect(readout.locator(".bot-readout-head")).toContainText(
        `Bar ${bar + 1} of`,
      );
      await check(`readout on bar ${bar + 1}`);
    }
    await chart.getByLabel("Cash", { exact: true }).check();
    for (const lower of ["Bar return %", "Costs ($)", "Exposure %"]) {
      await chart.getByRole("radio", { name: lower, exact: true }).click();
      await check(`${lower} panel`);
    }
    await chart.getByLabel("Cash", { exact: true }).uncheck();
    await chart.getByRole("radio", { name: "Return (%)", exact: true }).click();
    await check("return scale");
    await chart.getByRole("radio", { name: "Dollars ($)", exact: true }).click();
    await chart
      .getByRole("radiogroup", { name: "Chart scope" })
      .getByRole("radio", { name: "AAPL", exact: true })
      .click();
    await expect(readout).toContainText("Close");
    await check("AAPL chart");
    for (const view of ["Baselines", "Supervisor"]) {
      await card.getByRole("tab", { name: view, exact: true }).click();
      await expect(card.getByRole("tabpanel")).toBeVisible();
      if (view === "Baselines")
        await expect(card.getByRole("region", { name: "Baseline figures" })).toBeVisible();
      else await expect(card.locator(".bot-verdicts > li").first()).toBeVisible();
      await check(`${view} view`);
    }
  }
});

test("a breaker reset rebases the chart's breaker drawdown to the server's", async ({
  page,
}) => {
  test.setTimeout(240000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const demo = await page.request.post("/api/demo", { data: {} });
  const { dataset_id } = (await demo.json()) as { dataset_id: string };
  const strategy = (await (
    await page.request.post("/api/strategies", {
      data: {
        name: "Bot e2e reset " + Date.now().toString(36),
        type: "buy_hold",
        symbols: ["AAPL", "MSFT"],
      },
    })
  ).json()) as { id: string };
  // A tight gate: 1% to reduce, 2% to halt, so the seeded history trips it.
  const policy = { d_reduce: 0.01, d_halt: 0.02, rebalance_band: 0.02 };
  const name = "Reset bot " + Date.now().toString(36);
  const created = await page.request.post("/api/paper-accounts", {
    data: {
      name,
      mode: "replay",
      feed: "yahoo",
      config: { dataset_id, strategy_id: strategy.id, capital: 100000, risk_policy: policy },
      risk_policy: policy,
    },
  });
  expect(created.ok()).toBeTruthy();
  const { id } = (await created.json()) as { id: string };
  expect(
    (
      await page.request.post(`/api/paper-accounts/${id}/control`, {
        data: { action: "start" },
      })
    ).ok(),
  ).toBeTruthy();

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/#bot");
  const card = page
    .locator("article.bot-card")
    .filter({ has: page.getByRole("heading", { name, exact: true }) });
  await expect(card).toBeVisible();
  const pills = card.getByRole("list", { name: "Bot state" });
  await card.getByRole("button", { name: "Step 25 bars", exact: true }).click();
  await expect(metric(card, "Bars processed")).toHaveText("25", { timeout: 60000 });
  const halted = await account(page, name);
  expect(halted.state.risk?.breaker_state, "a 2% halt trips on the seeded fixture").toBe(
    "halt",
  );
  await expect(pills).toContainText("Breaker: Halted");

  const chart = card.locator(".bot-chart");
  const plot = chart.locator(".bot-plot svg");
  const readout = chart.locator(".bot-readout");
  const field = (label: string) =>
    readout
      .locator("dl > div")
      .filter({ has: page.locator("dt", { hasText: exact(label) }) })
      .locator("dd");
  const lifetime = (a: Account) => {
    const eq = a.state.equity.map((p) => p.equity);
    return eq.at(-1)! / Math.max(...eq) - 1;
  };
  // Halted and never reset: the breaker peak is the lifetime peak.
  expectPercent(await field("Breaker drawdown").textContent(), -halted.state.risk!.drawdown!);
  await expect(field("Lifetime drawdown")).toHaveCount(0);
  await expect(field("Regime")).toHaveText("Halted");
  expect(await plot.locator(".bot-band.halt").count()).toBeGreaterThan(0);

  await card.getByRole("button", { name: "Reset breaker", exact: true }).click();
  await expect(pills).toContainText("Breaker: Normal");
  const reset = await account(page, name);
  expect(reset.state.risk?.drawdown).toBe(0);
  expect(reset.state.decisions?.at(-1)?.action).toBe("reset_breaker");
  // The reset record names the bar it was applied on: the last one processed.
  const resetBar = reset.state.decisions!.at(-1)!.bar_timestamp;
  expect(resetBar).toBeTruthy();
  expect(resetBar).toBe(reset.state.last_timestamp);
  expect(reset.state.equity.at(-1)!.timestamp).toBe(resetBar);
  const barCount = reset.state.equity.length;
  // The reset rebased the breaker peak; the lifetime peak stays.
  await expect(field("Breaker drawdown")).toHaveText("0.00%");
  await expect(field("Lifetime drawdown")).toHaveText(pct(lifetime(reset)));
  await expect(field("Regime")).toHaveText("Normal");
  await expect(readout.getByRole("list", { name: "On this bar" })).toContainText(
    "Breaker reset",
  );
  // The chart puts the reset on that exact bar, and on no other.
  const printed = new Date(resetBar!).toISOString().slice(0, 16).replace("T", " ") + " UTC";
  await expect(readout.locator(".bot-readout-head strong")).toHaveText(printed);
  await expect(readout.locator(".bot-readout-head")).toContainText(
    `Bar ${barCount} of ${barCount}`,
  );
  await card.getByRole("button", { name: "Step 5 bars", exact: true }).click();
  await expect(metric(card, "Bars processed")).toHaveText("30", { timeout: 60000 });
  const after = await account(page, name);
  const points = after.state.equity.length;
  await expect(readout.locator(".bot-readout-head")).toContainText(
    `Bar ${points} of ${points}`,
  );
  // The plotted breaker drawdown keeps matching the server after the reset,
  // and the halt limit is drawn against it.
  expectPercent(await field("Breaker drawdown").textContent(), -after.state.risk!.drawdown!);
  const life = lifetime(after);
  if (Math.abs(life + after.state.risk!.drawdown!) > 1e-9)
    await expect(field("Lifetime drawdown")).toHaveText(pct(life));
  else await expect(field("Lifetime drawdown")).toHaveCount(0);
  expect(life).toBeLessThan(-after.state.risk!.drawdown! + 1e-12);
  await expect(field("Regime")).toHaveText(
    regimeNames[after.state.risk?.breaker_state ?? "normal"],
  );
  await expect(plot.locator("text", { hasText: "Breaker drawdown from peak" })).toBeVisible();
  await expect(plot.locator("text", { hasText: "Halt -2%" })).toBeVisible();

  // Scrubbing back to the recorded bar finds the reset there, and not on its
  // neighbours: it sits on the exact bar the server stamped.
  const scrub = chart.getByLabel("Inspect bar on chart").first();
  const events = readout.getByRole("list", { name: "On this bar" });
  await scrub.fill(String(barCount - 1));
  await expect(readout.locator(".bot-readout-head")).toContainText(
    `Bar ${barCount} of ${points}`,
  );
  await expect(readout.locator(".bot-readout-head strong")).toHaveText(printed);
  await expect(events).toContainText("Breaker reset");
  for (const neighbour of [barCount - 2, barCount]) {
    await scrub.fill(String(neighbour));
    await expect(readout.locator(".bot-readout-head")).toContainText(
      `Bar ${neighbour + 1} of ${points}`,
    );
    await expect(readout.locator(".bot-readout-head strong")).not.toHaveText(printed);
    await expect(readout).not.toContainText("Breaker reset");
  }
  expect(errors).toEqual([]);
});

test("an idle cash yield set on the form is sent and saved as a fraction", async ({
  page,
}) => {
  const demo = await page.request.post("/api/demo", { data: {} });
  const { dataset_id } = (await demo.json()) as { dataset_id: string };
  const suffix = Date.now().toString(36);
  const strategy = (await (
    await page.request.post("/api/strategies", {
      data: { name: "Bot e2e yield " + suffix, type: "buy_hold", symbols: ["AAPL", "MSFT"] },
    })
  ).json()) as { id: string };

  // An existing bot keeps the form behind its toggle from the first paint.
  const seeded = await page.request.post("/api/paper-accounts", {
    data: {
      name: "Seed bot " + suffix,
      mode: "replay",
      feed: "yahoo",
      config: { dataset_id, strategy_id: strategy.id, capital: 100000, risk_policy: {} },
      risk_policy: {},
    },
  });
  expect(seeded.ok()).toBeTruthy();

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/#bot");
  const toggle = page.locator("details.bot-new > summary");
  await expect(toggle).toBeVisible();
  await toggle.click();
  const form = page.locator("form.bot-form");
  const name = "Yield bot " + suffix;
  await form.getByLabel("Name", { exact: true }).fill(name);
  await form
    .getByRole("combobox", { name: "Strategy", exact: true })
    .selectOption(strategy.id);
  await form
    .getByRole("combobox", { name: "Market history", exact: true })
    .selectOption(dataset_id);
  await form.getByLabel("Idle cash yield (% / yr)").fill("4");
  const createRequest = page.waitForRequest(
    (r) =>
      r.method() === "POST" && new URL(r.url()).pathname === "/api/paper-accounts",
  );
  await form.getByRole("button", { name: "Create paper bot" }).click();
  const sent = (await createRequest).postDataJSON() as {
    config: { cash_yield?: number };
  };
  expect(sent.config.cash_yield).toBeCloseTo(0.04, 12);
  await expect(
    page.locator("article.bot-card").filter({
      has: page.getByRole("heading", { name, exact: true }),
    }),
  ).toBeVisible();
  const saved = await account(page, name);
  expect(saved.config.cash_yield).toBeCloseTo(0.04, 12);
});

test("market fetch defaults to the last three years and quick-fills symbol sets", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/#tools/market-fetch");
  const today = new Date();
  const end = today.toISOString().slice(0, 10);
  const start = new Date(
    Date.UTC(today.getUTCFullYear() - 3, today.getUTCMonth(), today.getUTCDate()),
  )
    .toISOString()
    .slice(0, 10);
  await expect(page.getByLabel("From", { exact: true })).toHaveValue(start);
  await expect(page.getByLabel("Until (exclusive)")).toHaveValue(end);
  const symbols = page.getByLabel("Symbols", { exact: true });
  await expect(symbols).toHaveValue("AAPL,MSFT,SPY");
  await page.getByRole("button", { name: "Multi-asset ETFs (8)" }).click();
  await expect(symbols).toHaveValue("SPY,QQQ,IWM,EFA,TLT,IEF,GLD,DBC");
  await page.getByRole("button", { name: "US Mega-Cap + SPY" }).click();
  await expect(symbols).toHaveValue("AAPL,MSFT,NVDA,AMZN,GOOGL,SPY");
});

test("a dual-momentum strategy created in the tool can be picked for a bot", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/#tools/strategy-create");
  const suffix = Date.now().toString(36);
  const name = "Dual momentum " + suffix;
  const template = page.getByLabel("Rule template");
  for (const type of ["momentum_12_1", "tsmom", "reversal_5d", "random_control"])
    await expect(template.locator("option[value=" + type + "]")).toHaveCount(1);
  await expect(
    page.getByLabel("Rebalance allocation").locator("option[value=hrp]"),
  ).toHaveCount(1);
  await expect(page.getByLabel("Target volatility (% / yr)")).toHaveValue("12");
  await expect(page.getByLabel("Random seed")).toHaveValue("42");

  await page.getByLabel("Strategy name").fill(name);
  await template.selectOption("momentum_12_1");
  await page.getByLabel("Symbols", { exact: true }).fill("AAPL,MSFT,SPY");
  await page.getByLabel("Absolute momentum cash filter (12-1)").check();
  await page.getByLabel("Top K symbols").fill("2");
  const request = page.waitForRequest(
    (r) => r.method() === "POST" && new URL(r.url()).pathname === "/api/strategies",
  );
  await page.getByRole("button", { name: "Save strategy" }).click();
  const sent = (await request).postDataJSON() as Record<string, unknown>;
  expect(sent.type).toBe("momentum_12_1");
  expect(sent.absolute_filter).toBe(true);
  expect(sent.top_k).toBe(2);
  // Fields for other templates are not sent.
  expect(sent).not.toHaveProperty("target_vol");
  expect(sent).not.toHaveProperty("seed");
  await expect
    .poll(async () => {
      const list = (await (await page.request.get("/api/strategies")).json()) as {
        name: string;
        type: string;
        absolute_filter?: boolean;
        top_k?: number | null;
      }[];
      const saved = list.find((s) => s.name === name);
      return saved && [saved.type, saved.absolute_filter, saved.top_k].join();
    })
    .toBe("momentum_12_1,true,2");

  // The target volatility is typed as a percentage and sent as a fraction.
  const vol = name + " vol";
  await page.getByLabel("Strategy name").fill(vol);
  await template.selectOption("tsmom");
  await page.getByLabel("Target volatility (% / yr)").fill("15");
  const volRequest = page.waitForRequest(
    (r) => r.method() === "POST" && new URL(r.url()).pathname === "/api/strategies",
  );
  await page.getByRole("button", { name: "Save strategy" }).click();
  const volSent = (await volRequest).postDataJSON() as Record<string, unknown>;
  expect(volSent.type).toBe("tsmom");
  expect(volSent.target_vol).toBeCloseTo(0.15, 12);
  expect(volSent).not.toHaveProperty("absolute_filter");
  expect(volSent).not.toHaveProperty("top_k");

  const list = (await (await page.request.get("/api/strategies")).json()) as {
    id: string;
    name: string;
  }[];
  const saved = list.find((s) => s.name === name)!;
  await page.goto("about:blank");
  await page.goto("/#bot");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Bot");
  const toggle = page.locator("details.bot-new > summary");
  if (await toggle.count()) await toggle.click();
  await expect(
    page.locator('form.bot-form select[name="strategy_id"] option[value="' + saved.id + '"]'),
  ).toHaveCount(1);
});

test("bots can be filtered by status, opt into the supervisor and be removed", async ({
  page,
}) => {
  test.setTimeout(180000);
  const demo = await page.request.post("/api/demo", { data: {} });
  const { dataset_id } = (await demo.json()) as { dataset_id: string };
  const suffix = Date.now().toString(36);
  const strategy = (await (
    await page.request.post("/api/strategies", {
      data: { name: "Bot e2e manage " + suffix, type: "buy_hold", symbols: ["AAPL", "MSFT"] },
    })
  ).json()) as { id: string };
  const activeName = "Active bot " + suffix;
  const stoppedName = "Stopped bot " + suffix;
  // One bot already exists, so the form sits behind its toggle from the first paint.
  const seeded = await page.request.post("/api/paper-accounts", {
    data: {
      name: stoppedName,
      mode: "replay",
      feed: "yahoo",
      config: { dataset_id, strategy_id: strategy.id, capital: 100000, risk_policy: {} },
      risk_policy: {},
    },
  });
  expect(seeded.ok()).toBeTruthy();

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/#bot");
  await page.locator("details.bot-new > summary").click();
  const form = page.locator("form.bot-form");
  await form.getByLabel("Name", { exact: true }).fill(activeName);
  await form
    .getByRole("combobox", { name: "Strategy", exact: true })
    .selectOption(strategy.id);
  await form
    .getByRole("combobox", { name: "Market history", exact: true })
    .selectOption(dataset_id);
  // Plain bots leave the supervisor out until it is switched on.
  const supervisor = form.getByLabel("Enable Qwen supervisor (shadow)");
  await expect(supervisor).not.toBeChecked();
  // Forward mode names fixture history as replay-only and links to live data.
  await form.getByRole("combobox", { name: "Mode", exact: true }).selectOption("forward");
  await expect(
    form.locator('select[name="dataset_id"] option[value="' + dataset_id + '"]'),
  ).toContainText("(synthetic \u2014 replay only)");
  await expect(
    form.getByRole("button", { name: "Fetch real Yahoo data" }),
  ).toBeVisible();
  await form.getByRole("combobox", { name: "Mode", exact: true }).selectOption("replay");
  await expect(
    form.locator('select[name="dataset_id"] option[value="' + dataset_id + '"]'),
  ).not.toContainText("replay only");
  await expect(
    form.getByRole("button", { name: "Fetch real Yahoo data" }),
  ).toHaveCount(0);
  await supervisor.check();
  const createRequest = page.waitForRequest(
    (r) =>
      r.method() === "POST" && new URL(r.url()).pathname === "/api/paper-accounts",
  );
  await form.getByRole("button", { name: "Create paper bot" }).click();
  const sent = (await createRequest).postDataJSON() as {
    supervisor_policy?: { enabled: boolean; mode: string };
  };
  expect(sent.supervisor_policy).toEqual({ enabled: true, mode: "shadow" });
  const activeCard = page.locator("article.bot-card").filter({
    has: page.getByRole("heading", { name: activeName, exact: true }),
  });
  await expect(activeCard).toBeVisible();
  const saved = (await account(page, activeName)) as Account & {
    supervisor_policy?: { enabled: boolean; mode: string };
  };
  expect(saved.supervisor_policy?.enabled).toBe(true);
  expect(saved.supervisor_policy?.mode).toBe("shadow");

  // Stop the seeded bot from its card; the other stays created (active).
  const stoppedCard = page.locator("article.bot-card").filter({
    has: page.getByRole("heading", { name: stoppedName, exact: true }),
  });
  await stoppedCard.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(stoppedCard.locator(".bot-pills")).toContainText("Stopped");

  // Filter pills: All is the default, and the counts follow the server's list.
  const list = (await (await page.request.get("/api/paper-accounts")).json()) as Account[];
  const stoppedCount = list.filter((a) => a.status === "stopped").length;
  const filter = page.getByRole("radiogroup", { name: "Filter bots" });
  const pill = (n: string) => filter.getByRole("radio", { name: new RegExp("^" + n + " \\(") });
  await expect(pill("All")).toHaveAttribute("aria-checked", "true");
  await expect(pill("All")).toHaveText("All (" + list.length + ")");
  await expect(pill("Stopped")).toHaveText("Stopped (" + stoppedCount + ")");
  await expect(pill("Active")).toHaveText("Active (" + (list.length - stoppedCount) + ")");
  await pill("Active").click();
  await expect(pill("Active")).toHaveAttribute("aria-checked", "true");
  await expect(activeCard).toBeVisible();
  await expect(stoppedCard).toHaveCount(0);
  await pill("Stopped").click();
  await expect(stoppedCard).toBeVisible();
  await expect(activeCard).toHaveCount(0);
  await pill("All").click();
  await expect(activeCard).toBeVisible();
  await expect(stoppedCard).toBeVisible();

  // A running bot cannot be removed; a stopped one can, after a confirmation.
  const item = (heading: string) =>
    page.locator(".bot-item").filter({
      has: page.getByRole("heading", { name: heading, exact: true }),
    });
  await activeCard.getByRole("button", { name: "Start", exact: true }).click();
  await expect(activeCard.locator(".bot-pills")).toContainText("Running");
  await expect(item(activeName).getByRole("button", { name: "Remove bot" })).toHaveCount(0);

  const stopped = item(stoppedName);
  await stopped.getByRole("button", { name: "Remove bot" }).click();
  await expect(stopped.getByRole("button", { name: "Confirm remove" })).toBeVisible();
  await stopped.getByRole("button", { name: "Cancel" }).click();
  await expect(stopped.getByRole("button", { name: "Confirm remove" })).toHaveCount(0);
  // Cancelling removes nothing.
  expect((await account(page, stoppedName)).status).toBe("stopped");
  await stopped.getByRole("button", { name: "Remove bot" }).click();
  const deleted = page.waitForResponse(
    (r) => r.request().method() === "DELETE" && /\/api\/paper-accounts\/[^/]+$/.test(new URL(r.url()).pathname),
  );
  await stopped.getByRole("button", { name: "Confirm remove" }).click();
  expect((await deleted).ok()).toBeTruthy();
  await expect(stoppedCard).toHaveCount(0);
  const after = (await (await page.request.get("/api/paper-accounts")).json()) as Account[];
  expect(after.some((a) => a.name === stoppedName)).toBe(false);

  // Clean up: stop the running bot, then remove it too.
  await activeCard.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(activeCard.locator(".bot-pills")).toContainText("Stopped");
  await item(activeName).getByRole("button", { name: "Remove bot" }).click();
  await item(activeName).getByRole("button", { name: "Confirm remove" }).click();
  await expect(activeCard).toHaveCount(0);
});

test("the supervisor tab compares its verdicts with a 0ms deadband", async ({
  page,
}) => {
  const demo = await page.request.post("/api/demo", { data: {} });
  const { dataset_id } = (await demo.json()) as { dataset_id: string };
  const suffix = Date.now().toString(36);
  const strategy = (await (
    await page.request.post("/api/strategies", {
      data: { name: "Bot e2e shadow " + suffix, type: "buy_hold", symbols: ["AAPL", "MSFT"] },
    })
  ).json()) as { id: string };
  const name = "Shadow bot " + suffix;
  const created = await page.request.post("/api/paper-accounts", {
    data: {
      name,
      mode: "replay",
      feed: "yahoo",
      config: { dataset_id, strategy_id: strategy.id, capital: 100000, risk_policy: {} },
      risk_policy: {},
      supervisor_policy: { enabled: true, mode: "shadow" },
    },
  });
  expect(created.ok()).toBeTruthy();
  const { id } = (await created.json()) as { id: string };

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/#bot");
  const card = page.locator("article.bot-card").filter({
    has: page.getByRole("heading", { name, exact: true }),
  });
  await card.getByRole("tab", { name: "Supervisor" }).click();
  const section = card.getByRole("region", { name: "Shadow comparison" });
  const response = page.waitForResponse(
    (r) =>
      r.request().method() === "GET" &&
      new URL(r.url()).pathname === "/api/paper-accounts/" + id + "/shadow-eval",
  );
  await section.getByRole("button", { name: "Compare vs 0ms deadband" }).click();
  const answer = await response;
  if (answer.ok()) {
    // No verdicts are recorded yet, so the comparison asks for more of them.
    await expect(section.locator(".bot-verdict")).toHaveText(
      /^(Beats 0ms deadband|Does not beat 0ms deadband yet|Need more bars\/verdicts)$/,
    );
  } else {
    await expect(section.getByRole("alert")).not.toBeEmpty();
  }
  await page.request.delete("/api/paper-accounts/" + id);
});
