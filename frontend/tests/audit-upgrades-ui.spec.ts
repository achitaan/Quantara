import type { Locator, Page } from "@playwright/test";
import { test, expect } from "./fixtures";

/**
 * The audit-upgrade screens against the real API (no mocks): the operator
 * kill switch on #bot, the adaptive HRP / shrunk GMV allocation tool, and the
 * bi-temporal memory history with atomic erasure. Setup is plain API calls;
 * everything checked is driven through the screens a person would use.
 */

type Account = {
  id: string;
  name: string;
  status: string;
  kill_switch?: boolean;
  kill_switch_reason?: string | null;
  state: {
    steps: number;
    fills: unknown[];
    decisions?: { action: string }[];
  };
};

type Memory = {
  id: string;
  name: string;
  value: string;
  invalid_at?: string | null;
};

const metric = (card: Locator, name: string) =>
  card
    .locator(".bot-metrics > div")
    .filter({
      has: card.page().locator("dt", { hasText: new RegExp("^" + name + "$") }),
    })
    .locator("dd");

/** A stat in a result's metric strip, by its label. */
const stat = (scope: Locator, name: string) =>
  scope
    .locator(".quant-metrics > div")
    .filter({
      has: scope.page().locator("small", { hasText: new RegExp("^" + name + "$") }),
    })
    .locator("strong")
    .first();

async function paper(page: Page, id: string): Promise<Account> {
  const list = (await (
    await page.request.get("/api/paper-accounts")
  ).json()) as Account[];
  const found = list.find((a) => a.id === id);
  expect(found, "the bot is saved on the server").toBeTruthy();
  return found!;
}

/** A fresh replay bot under the Balanced risk gate on the demo history. */
async function seedBot(page: Page, name: string) {
  const demo = await page.request.post("/api/demo", { data: {} });
  expect(demo.ok(), "demo data must load").toBeTruthy();
  const { dataset_id } = (await demo.json()) as { dataset_id: string };
  const strategy = await page.request.post("/api/strategies", {
    data: {
      name: name + " strategy",
      type: "buy_hold",
      symbols: ["AAPL", "MSFT"],
    },
  });
  expect(strategy.ok()).toBeTruthy();
  const { id: strategy_id } = (await strategy.json()) as { id: string };
  const policy = { d_reduce: 0.1, d_halt: 0.2, rebalance_band: 0.02 };
  const created = await page.request.post("/api/paper-accounts", {
    data: {
      name,
      mode: "replay",
      feed: "yahoo",
      config: { dataset_id, strategy_id, capital: 100000, risk_policy: policy },
      risk_policy: policy,
    },
  });
  expect(created.ok()).toBeTruthy();
  return ((await created.json()) as { id: string }).id;
}

/** Visible text under 13px, or short of WCAG AA against what is behind it, inside `scope`. */
async function readingProblems(scope: Locator) {
  return scope.evaluate((root) => {
    const parse = (c: string) => {
      const m = c.match(/rgba?\(([^)]+)\)/);
      if (!m) return [0, 0, 0, 0];
      const p = m[1].split(/[ ,/]+/).map(Number);
      return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
    };
    const over = (top: number[], under: number[]) =>
      [0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3])).concat(1);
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
    for (const el of [root, ...Array.from(root.querySelectorAll("*"))]) {
      if (
        el.closest(
          ".sr-only, script, style, svg, [disabled], [aria-disabled='true']",
        )
      )
        continue;
      const own = Array.from(el.childNodes).some(
        (n) => n.nodeType === 3 && (n.textContent ?? "").trim().length > 0,
      );
      const rect = el.getBoundingClientRect();
      if (!own || rect.width === 0 || rect.height === 0) continue;
      const style = getComputedStyle(el);
      const size = parseFloat(style.fontSize);
      const words = (el.textContent ?? "").trim().slice(0, 22);
      if (size < 13) bad.push(`small ${el.tagName.toLowerCase()} ${size}px "${words}"`);
      let opacity = 1;
      for (let n: Element | null = el; n; n = n.parentElement)
        opacity *= parseFloat(getComputedStyle(n).opacity);
      const color = parse(style.color);
      const back = behind(el);
      const fore = over([color[0], color[1], color[2], color[3] * opacity], back);
      const ratio =
        (Math.max(lum(fore), lum(back)) + 0.05) /
        (Math.min(lum(fore), lum(back)) + 0.05);
      const bold = parseInt(style.fontWeight, 10) >= 700;
      if (ratio < (size >= 24 || (size >= 18.66 && bold) ? 3 : 4.5))
        bad.push(
          `contrast ${el.tagName.toLowerCase()}.${String(el.className).split(" ")[0]} ${ratio.toFixed(2)} "${words}"`,
        );
    }
    return bad;
  });
}

test.describe("audit upgrades, real backend", () => {
  test("the kill switch blocks new buys, survives a reload and is released", async ({
    page,
  }) => {
    test.setTimeout(180000);
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.message));
    const name = "Kill switch bot " + Date.now().toString(36);
    const id = await seedBot(page, name);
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
    const story = card.locator(".bot-story").first();
    await expect(pills).toContainText("Running");
    await expect(pills).not.toContainText("Kill switch on");

    // Engage: the pill and the sentence appear, and the server recorded it.
    await card.getByRole("button", { name: "Kill switch", exact: true }).click();
    await expect(pills.getByText("Kill switch on", { exact: true })).toBeVisible();
    await expect(story).toContainText(
      "Kill switch is active — new buys are blocked while sells remain allowed.",
    );
    await expect(
      card.getByRole("button", { name: "Release kill switch", exact: true }),
    ).toBeVisible();
    const engaged = await paper(page, id);
    expect(engaged.kill_switch).toBe(true);
    expect(engaged.kill_switch_reason).toBe("Operator kill switch");

    // Replaying bars under the switch buys nothing, and the trace says why.
    await card.getByRole("button", { name: "Step 5 bars", exact: true }).click();
    await expect(metric(card, "Bars processed")).toHaveText("5", { timeout: 60000 });
    const stepped = await paper(page, id);
    expect(stepped.state.fills).toHaveLength(0);
    expect(
      (stepped.state.decisions ?? []).some((d) => d.action === "kill_switch_block"),
    ).toBe(true);
    await expect(metric(card, "Fills")).toHaveText("0");
    const trace = card.locator("details.bot-trace");
    await trace.locator("summary").click();
    await expect(trace.locator(".bot-trace-list")).toContainText(
      "Blocked new buys (kill switch)",
    );

    // It is the server's state, so it survives a reload.
    await page.reload();
    await expect(card).toBeVisible();
    await expect(pills.getByText("Kill switch on", { exact: true })).toBeVisible();
    await expect(story).toContainText("Kill switch is active");

    // Release: the pill and the sentence go, and the server agrees.
    await card
      .getByRole("button", { name: "Release kill switch", exact: true })
      .click();
    await expect(pills.getByText("Kill switch on", { exact: true })).toHaveCount(0);
    await expect(story).not.toContainText("Kill switch is active");
    await expect(
      card.getByRole("button", { name: "Kill switch", exact: true }),
    ).toBeVisible();
    expect((await paper(page, id)).kill_switch).toBe(false);

    // Stopping hides the switch with the other lifecycle buttons.
    await card.getByRole("button", { name: "Stop", exact: true }).click();
    await expect(pills).toContainText("Stopped");
    await expect(card.getByRole("button", { name: /kill switch/i })).toHaveCount(0);
    expect((await page.request.delete("/api/paper-accounts/" + id)).ok()).toBeTruthy();
    expect(errors).toEqual([]);
  });

  test("adaptive allocation recommends HRP or shrunk GMV with both weight sets", async ({
    page,
  }) => {
    test.setTimeout(120000);
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.message));
    const demo = await page.request.post("/api/demo", { data: {} });
    expect(demo.ok()).toBeTruthy();
    const { dataset_id } = (await demo.json()) as { dataset_id: string };

    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/#tools");
    const stats = page.locator(
      'section[aria-labelledby="group-Quant & statistics"]',
    );
    await stats.getByRole("link", { name: "Adaptive allocation", exact: true }).click();
    const tool = page.getByRole("region", { name: "Adaptive allocation", exact: true });
    await expect(tool).toBeVisible();
    await expect(page).toHaveURL(/#tools\/adaptive-allocation$/);
    await tool.getByLabel("Price history").selectOption(dataset_id);
    await expect(tool.getByLabel("Condition number limit")).toHaveValue("50");
    await expect(
      tool.getByLabel("Minimum observations per asset (T/N)"),
    ).toHaveValue("60");

    const sent = page.waitForRequest(
      (r) =>
        r.method() === "POST" &&
        new URL(r.url()).pathname === "/api/quant/adaptive-allocation",
    );
    const accepted = page.waitForResponse(
      (r) =>
        r.request().method() === "POST" &&
        new URL(r.url()).pathname === "/api/quant/adaptive-allocation",
    );
    await tool.getByRole("button", { name: "Compare allocations" }).click();
    expect((await sent).postDataJSON()).toMatchObject({
      dataset_id,
      condition_threshold: 50,
      min_ratio_tn: 60,
    });
    const { id: jobId } = (await (await accepted).json()) as { id: string };

    const out = page.getByRole("region", { name: "Result", exact: true });
    await expect(out).toBeVisible({ timeout: 60000 });
    const job = (await (await page.request.get("/api/jobs/" + jobId)).json()) as {
      status: string;
      result: {
        recommended_method: string;
        symbols: string[];
        observations: number;
        recommended_weights: Record<string, number>;
        hrp_weights: Record<string, number>;
        shrunk_gmv_weights: Record<string, number>;
      };
    };
    expect(job.status).toBe("complete");
    const result = job.result;

    await expect(
      out.getByRole("region", { name: "What stands out" }).getByRole("listitem").first(),
    ).toBeVisible();
    await expect(stat(out, "Recommended")).toHaveText(
      result.recommended_method === "hrp" ? "HRP" : "Shrunk GMV",
    );
    await expect(stat(out, "Condition number")).toHaveText(/^[\d,.]+$/);
    await expect(stat(out, "T/N")).toHaveText(/^[\d,.]+$/);
    await expect(stat(out, "Observations")).toHaveText(
      result.observations.toLocaleString("en"),
    );

    const weights = out.getByRole("region", { name: "Allocation weights" });
    await expect(weights.locator("thead th")).toHaveText([
      "Symbol",
      "Recommended",
      "HRP",
      "Shrunk GMV",
    ]);
    await expect(weights.locator("tbody tr")).toHaveCount(result.symbols.length);
    const pct = (w: number) => (w * 100).toFixed(1) + "%";
    for (const symbol of result.symbols) {
      const row = weights.locator("tbody tr").filter({
        has: page.locator("th", { hasText: new RegExp("^" + symbol + "$") }),
      });
      await expect(row.locator("td")).toHaveText([
        pct(result.recommended_weights[symbol]),
        pct(result.hrp_weights[symbol]),
        pct(result.shrunk_gmv_weights[symbol]),
      ]);
    }
    await expect(out.getByRole("heading", { name: "Assumptions" })).toBeVisible();
    await expect(out.getByRole("heading", { name: "Limitations" })).toBeVisible();
    await expect(out).toContainText("Research only; not investment advice");
    expect(await readingProblems(out)).toEqual([]);
    expect(errors).toEqual([]);
  });

  test("memory keeps superseded values as history, and Erase all removes the chain", async ({
    page,
  }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/#tools/memory");
    const panel = page.getByRole("region", { name: "Edit memory", exact: true });
    await expect(panel).toBeVisible();
    const items = panel.locator(".field-item").filter({ hasText: "Risk limit" });
    const history = panel.getByLabel("Show history");
    await expect(history).not.toBeChecked();

    for (const value of ["10%", "15%"]) {
      await panel.getByLabel("Preference", { exact: true }).fill("Risk limit");
      await panel.getByLabel("Value", { exact: true }).fill(value);
      await panel.getByRole("button", { name: "Save preference" }).click();
      await expect(items.first()).toContainText(value);
    }
    // Without history only the current value is listed, as before.
    await expect(items).toHaveCount(1);
    await expect(items).toContainText("15%");
    await expect(items).not.toContainText("Superseded");
    await expect(items.getByRole("button", { name: "Forget" })).toBeVisible();

    // With history the replaced value is listed too, labelled in words.
    await history.check();
    await expect(items).toHaveCount(2);
    const current = items.filter({ hasText: "15%" });
    const replaced = items.filter({ hasText: "10%" });
    await expect(current.locator(".memory-status")).toHaveText("Active");
    await expect(replaced.locator(".memory-status")).toHaveText("Superseded");
    await expect(replaced).toContainText(/From \d{4}-\d{2}-\d{2}, replaced \d{4}-\d{2}-\d{2}/);
    await expect(replaced.getByRole("button", { name: "Forget" })).toHaveCount(0);
    await expect(current.getByRole("button", { name: "Forget" })).toBeVisible();

    // Erase all removes the value and every earlier version in one step.
    await current.getByRole("button", { name: "Erase all" }).click();
    await expect(panel.getByRole("status")).toHaveText(
      "Erased preference and all earlier versions.",
    );
    await expect(items).toHaveCount(0);
    await expect(history).toBeChecked();
    const left = (await (
      await page.request.get("/api/companion/memory?include_history=true")
    ).json()) as Memory[];
    expect(left.filter((m) => m.name === "Risk limit")).toEqual([]);

    // Still gone after a reload, with history shown.
    await page.reload();
    await expect(panel).toBeVisible();
    await panel.getByLabel("Show history").check();
    await expect(items).toHaveCount(0);
    expect(errors).toEqual([]);
  });

  for (const theme of ["light", "dark"] as const)
    test(`the new controls are readable with AA contrast (${theme})`, async ({
      page,
    }) => {
      test.setTimeout(120000);
      await page.addInitScript(
        (t) => localStorage.setItem("quantara-theme", t),
        theme,
      );
      const name = "Readable kill bot " + theme + " " + Date.now().toString(36);
      const id = await seedBot(page, name);
      expect(
        (
          await page.request.post(`/api/paper-accounts/${id}/kill-switch`, {
            data: { active: true, reason: "Operator kill switch" },
          })
        ).ok(),
      ).toBeTruthy();
      const key = "Readable limit " + theme;
      for (const value of ["1", "2"])
        await page.request.put("/api/companion/memory", { data: { name: key, value } });

      for (const width of [1280, 390]) {
        await page.setViewportSize({ width, height: 900 });
        // The bot card with the kill switch on.
        await page.goto("about:blank");
        await page.goto("/#bot");
        const card = page
          .locator("article.bot-card")
          .filter({ has: page.getByRole("heading", { name, exact: true }) });
        await expect(card.getByText("Kill switch on", { exact: true })).toBeVisible();
        await card.getByRole("tab", { name: "Baselines" }).click();
        await expect(card.getByLabel("Impact model")).toHaveValue("fixed");
        await card.getByRole("tab", { name: "Live & charts" }).click();
        expect(await readingProblems(card.locator(".bot-card-head"))).toEqual([]);
        expect(await readingProblems(card.locator(".bot-story").first())).toEqual([]);
        expect(await readingProblems(card.locator(".bot-actions"))).toEqual([]);
        await card.getByRole("tab", { name: "Baselines" }).click();
        expect(
          await readingProblems(card.locator(".bot-section").first()),
        ).toEqual([]);
        // Memory with its history.
        await page.goto("/#tools/memory");
        const panel = page.getByRole("region", { name: "Edit memory", exact: true });
        await panel.getByLabel("Show history").check();
        await expect(
          panel.locator(".field-item").filter({ hasText: key }),
        ).toHaveCount(2);
        expect(await readingProblems(panel)).toEqual([]);
        expect(
          await page.evaluate(
            () => document.documentElement.scrollWidth > window.innerWidth,
          ),
        ).toBe(false);
      }

      // Clean up through the API.
      const all = (await (
        await page.request.get("/api/companion/memory?include_history=true")
      ).json()) as Memory[];
      const saved = all.find((m) => m.name === key && !m.invalid_at);
      if (saved) await page.request.post(`/api/companion/memory/${saved.id}/erase`);
      await page.request.delete("/api/paper-accounts/" + id);
    });

  test("impact model defaults to fixed and sends fixed or almgren from both Bot Evaluate and Backtest forms", async ({
    page,
  }) => {
    test.setTimeout(120000);
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.message));
    const name = "Impact bot " + Date.now().toString(36);
    const id = await seedBot(page, name);

    // 1. Bot Baselines evaluation form (/api/bot/evaluate).
    await page.goto("/#bot");
    const card = page
      .locator("article.bot-card")
      .filter({ has: page.getByRole("heading", { name, exact: true }) });
    await expect(card).toBeVisible();
    await card.getByRole("tab", { name: "Baselines" }).click();
    const evalSelect = card.getByLabel("Impact model");
    await expect(evalSelect).toHaveValue("fixed");
    const evalBtn = card.getByRole("button", { name: "Evaluate vs baselines" });

    const [evalFixedReq] = await Promise.all([
      page.waitForRequest(
        (r) => r.method() === "POST" && r.url().endsWith("/api/bot/evaluate"),
      ),
      evalBtn.click(),
    ]);
    expect(evalFixedReq.postDataJSON()).toMatchObject({ impact_model: "fixed" });
    await expect(evalBtn).toBeEnabled({ timeout: 30000 });

    await evalSelect.selectOption("almgren");
    const [evalAlmgrenReq] = await Promise.all([
      page.waitForRequest(
        (r) => r.method() === "POST" && r.url().endsWith("/api/bot/evaluate"),
      ),
      evalBtn.click(),
    ]);
    expect(evalAlmgrenReq.postDataJSON()).toMatchObject({ impact_model: "almgren" });
    await expect(evalBtn).toBeEnabled({ timeout: 30000 });

    // 2. Backtest form (/api/backtests).
    await page.goto("/#tools/backtest");
    const btPanel = page.getByRole("region", { name: "Run a backtest", exact: true });
    await expect(btPanel).toBeVisible();
    await btPanel.getByText("Execution settings", { exact: true }).click();
    const btSelect = btPanel.getByLabel("Impact model");
    await expect(btSelect).toHaveValue("fixed");
    const runBtn = btPanel.getByRole("button", { name: "Run simulation →" });

    const [btFixedReq] = await Promise.all([
      page.waitForRequest(
        (r) => r.method() === "POST" && r.url().endsWith("/api/backtests"),
      ),
      runBtn.click(),
    ]);
    expect(btFixedReq.postDataJSON()).toMatchObject({ impact_model: "fixed" });
    await expect(runBtn).toBeEnabled({ timeout: 30000 });

    await btSelect.selectOption("almgren");
    const [btAlmgrenReq] = await Promise.all([
      page.waitForRequest(
        (r) => r.method() === "POST" && r.url().endsWith("/api/backtests"),
      ),
      runBtn.click(),
    ]);
    expect(btAlmgrenReq.postDataJSON()).toMatchObject({ impact_model: "almgren" });
    await expect(runBtn).toBeEnabled({ timeout: 30000 });

    await page.request.delete("/api/paper-accounts/" + id);
    expect(errors).toEqual([]);
  });
});
