import type { Locator, Page } from "@playwright/test";
import { test, expect } from "./fixtures";

/**
 * The research lab against the real API: no mocks anywhere. Setup (the demo
 * history, strategy and one backtest) is plain API calls; every lab tool is
 * then driven through the screens a person would use.
 */

type Seed = { dataset_id: string; strategy_id: string; backtest_id: string };

async function seed(page: Page): Promise<Seed> {
  const demo = await page.request.post("/api/demo", { data: {} });
  expect(demo.ok(), "demo data must load").toBeTruthy();
  const ids = (await demo.json()) as {
    dataset_id: string;
    strategy_id: string;
  };
  const saved = (await (await page.request.get("/api/backtests")).json()) as {
    id: string;
    config?: { dataset_id?: string; strategy_id?: string };
  }[];
  let found = saved.find((b) => b.config?.dataset_id === ids.dataset_id);
  if (!found) {
    const job = await page.request.post("/api/backtests", {
      data: {
        dataset_id: ids.dataset_id,
        strategy_id: ids.strategy_id,
        capital: 100000,
      },
    });
    expect(job.ok(), "backtest job must be accepted").toBeTruthy();
    const { id } = (await job.json()) as { id: string };
    await expect
      .poll(
        async () =>
          (
            (await (await page.request.get("/api/jobs/" + id)).json()) as {
              status: string;
            }
          ).status,
        { timeout: 90000 },
      )
      .toBe("complete");
    const after = (await (await page.request.get("/api/backtests")).json()) as {
      id: string;
      config?: { dataset_id?: string };
    }[];
    found = after.find((b) => b.config?.dataset_id === ids.dataset_id);
  }
  expect(found, "a saved backtest on the demo history").toBeTruthy();
  return { ...ids, backtest_id: found!.id };
}

const result = (page: Page) =>
  page.getByRole("region", { name: "Result", exact: true });

/** Every visible word is at least 13px and nothing pushes the page sideways. */
async function readableOnPhone(page: Page) {
  await page.setViewportSize({ width: 390, height: 860 });
  await page.waitForTimeout(300);
  const found = await page.evaluate(() => {
    const small: string[] = [];
    for (const el of Array.from(document.querySelectorAll("body *"))) {
      if (el.closest(".sr-only, script, style, svg")) continue;
      const own = Array.from(el.childNodes).some(
        (n) => n.nodeType === 3 && (n.textContent ?? "").trim().length > 0,
      );
      const rect = el.getBoundingClientRect();
      if (!own || rect.width === 0 || rect.height === 0) continue;
      const size = parseFloat(getComputedStyle(el).fontSize);
      if (size < 13) small.push(`${el.tagName.toLowerCase()} ${size}px`);
    }
    return {
      small,
      sideways: document.documentElement.scrollWidth > window.innerWidth,
    };
  });
  expect(found.small).toEqual([]);
  expect(found.sideways).toBe(false);
}

/** Visible text that falls short of WCAG AA against what is behind it. */
async function weakContrast(page: Page) {
  return page.evaluate(() => {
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
    for (const el of Array.from(document.querySelectorAll("body *"))) {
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
      let opacity = 1;
      for (let n: Element | null = el; n; n = n.parentElement)
        opacity *= parseFloat(getComputedStyle(n).opacity);
      const color = parse(style.color);
      const back = behind(el);
      const fore = over(
        [color[0], color[1], color[2], color[3] * opacity],
        back,
      );
      const ratio =
        (Math.max(lum(fore), lum(back)) + 0.05) /
        (Math.min(lum(fore), lum(back)) + 0.05);
      const size = parseFloat(style.fontSize);
      const bold = parseInt(style.fontWeight, 10) >= 700;
      if (ratio < (size >= 24 || (size >= 18.66 && bold) ? 3 : 4.5))
        bad.push(
          `${el.tagName.toLowerCase()}.${String(el.className).split(" ")[0]} ${ratio.toFixed(2)} "${(el.textContent ?? "").trim().slice(0, 22)}"`,
        );
    }
    return bad;
  });
}
/** A stat in a result's metric strip, by its label. */
const stat = (scope: Locator, name: string) =>
  scope
    .locator(".quant-metrics > div")
    .filter({
      has: scope
        .page()
        .locator("small", { hasText: new RegExp("^" + name + "$") }),
    })
    .locator("strong")
    .first();

test.describe("research lab, real backend", () => {
  test("the Research lab group lists all five tools and each opens", async ({
    page,
  }) => {
    test.setTimeout(120000);
    await page.goto("/#tools");
    const group = page.locator('section[aria-labelledby="group-Research lab"]');
    await expect(group).toBeVisible();
    await expect(group.locator(".tool-row strong")).toHaveText([
      "Experiment journal",
      "Regime diagnostics",
      "Forecast comparison",
      "P&L & factor attribution",
      "Anomaly scanner (FDR)",
    ]);
    for (const name of [
      "Experiment journal",
      "Regime diagnostics",
      "Forecast comparison",
      "P&L & factor attribution",
      "Anomaly scanner (FDR)",
    ]) {
      await group.getByRole("link", { name, exact: true }).click();
      await expect(
        page.getByRole("region", { name, exact: true }),
      ).toBeVisible();
      await page.goBack();
      await expect(page.getByRole("heading", { name: "Tools" })).toBeVisible();
    }
  });

  test("PIT audit, a sealed holdout, journaled experiments and a comparison", async ({
    page,
  }) => {
    test.setTimeout(300000);
    const ids = await seed(page);
    await page.goto("/#tools/experiment-journal");
    await expect(
      page.getByRole("heading", { name: "Experiment journal", level: 1 }),
    ).toBeVisible();

    // 1. Point-in-time audit of the demo history.
    const auditForm = page.getByRole("form", { name: "Point-in-time audit" });
    await auditForm.getByLabel("Price history").selectOption(ids.dataset_id);
    await auditForm.getByRole("button", { name: "Run PIT audit" }).click();
    const audit = page.getByLabel("Point-in-time audit result");
    await expect(audit).toBeVisible();
    await expect(audit.locator(".status-pill")).toHaveText(
      /^(Ok|Warnings|Leakage detected)$/,
    );
    // The synthetic history is flagged, and survivorship is disclosed.
    await expect(audit.locator(".status-pill")).toHaveText("Warnings");
    await expect(audit).toContainText("Survivorship");
    await expect(audit).toContainText("Synthetic research fixture");

    // 2. Seal a frozen holdout.
    const sealForm = page.getByRole("form", { name: "Seal a frozen holdout" });
    await sealForm.getByLabel("Holdout name").fill("E2E final quarter");
    await sealForm.getByLabel("Price history").selectOption(ids.dataset_id);
    await expect(sealForm.getByLabel("Holdout starts")).not.toHaveValue("");
    await sealForm.getByRole("button", { name: "Seal frozen holdout" }).click();
    await expect(page.getByText("Sealed “E2E final quarter”.")).toBeVisible();
    const holdout = page
      .getByRole("list", { name: "Saved holdouts" })
      .getByRole("listitem")
      .filter({ hasText: "E2E final quarter" });
    await expect(holdout).toBeVisible();
    await expect(holdout.locator(".status-pill")).toHaveText("Sealed");
    await expect(holdout).toContainText("Development cutoff 2024-");
    await expect(holdout).toContainText("Holdout starts 2024-");

    // 3. Two development experiments on that holdout (never the sealed tail).
    const runForm = page.getByRole("form", {
      name: "Run a journaled experiment",
    });
    for (const [name, slippage] of [
      ["E2E dev run low cost", "1"],
      ["E2E dev run high cost", "25"],
    ] as const) {
      await runForm.getByLabel("Experiment name").fill(name);
      await runForm.getByLabel("Price history").selectOption(ids.dataset_id);
      await runForm.getByLabel("Strategy").selectOption(ids.strategy_id);
      await expect(runForm.getByLabel("Split")).toHaveValue("dev");
      await expect(
        runForm.getByLabel("Frozen holdout (optional)"),
      ).not.toHaveValue("");
      await runForm.getByLabel("Slippage (bps)").fill(slippage);
      await runForm.getByRole("button", { name: "Run experiment" }).click();
      const out = result(page);
      await expect(out).toContainText(name, { timeout: 120000 });
      await expect(out.locator(".status-pill").first()).toHaveText(
        /^(Promising|Inconclusive|Rejected)$/,
      );
      await expect(out.getByText("Why this verdict")).toBeVisible();
      await expect(out.locator(".lab-note").first()).toContainText(
        "development run",
      );
      expect(
        Number(
          (await stat(out, "Trials counted").innerText()).replace(/,/g, ""),
        ),
      ).toBeGreaterThan(0);
      await expect(
        page
          .getByRole("list", { name: "Saved experiments" })
          .getByRole("listitem")
          .filter({ hasText: name }),
      ).toBeVisible();
    }
    // The holdout was never touched by development runs.
    await expect(holdout.locator(".status-pill")).toHaveText("Sealed");

    // 4. Compare the two side by side.
    const saved = page.getByRole("list", { name: "Saved experiments" });
    const compare = page.getByRole("button", { name: "Compare selected" });
    await expect(compare).toBeDisabled();
    await saved.getByRole("checkbox", { name: "E2E dev run low cost" }).check();
    await expect(compare).toBeDisabled();
    await saved
      .getByRole("checkbox", { name: "E2E dev run high cost" })
      .check();
    await expect(compare).toBeEnabled();
    await compare.click();
    const table = page.getByLabel("Experiment comparison");
    await expect(table).toBeVisible();
    const body = table.locator("tbody tr");
    await expect(body).toHaveCount(2);
    await expect(table.locator("thead")).toContainText("Net Sharpe");
    await expect(table.locator("thead")).toContainText("95% interval");
    await expect(table.locator("thead")).toContainText("Deflated Sharpe");
    await expect(table.locator("thead")).toContainText("Verdict");
    // Ranked by net Sharpe: the cheaper run cannot rank below the dearer one.
    await expect(body.first()).toContainText("E2E dev run low cost");
    await readableOnPhone(page);
  });

  test("regime diagnostics, plain and conditioned on a backtest", async ({
    page,
  }) => {
    test.setTimeout(180000);
    const ids = await seed(page);
    await page.goto("/#tools/regime-diagnostics");
    const form = page.getByRole("form", { name: "Regime diagnostics" });
    await form.getByLabel("Price history").selectOption(ids.dataset_id);
    await form.getByRole("button", { name: "Diagnose regimes" }).click();
    const out = result(page);
    await expect(out).toBeVisible({ timeout: 60000 });
    await expect(
      out.getByRole("region", { name: "What stands out" }),
    ).toBeVisible();
    await expect(
      out.getByRole("heading", { name: "Causal volatility regime" }),
    ).toBeVisible();
    await expect(
      out.getByRole("heading", { name: "Trend and drawdown regime" }),
    ).toBeVisible();
    // The Markov-switching layer says out loud that it looks back over the whole sample.
    await expect(
      out.getByRole("heading", {
        name: "Markov-switching states (retrospective, full-sample fit)",
      }),
    ).toBeVisible();
    await expect(out).toContainText(/retrospective/i);
    await expect(
      out.getByRole("heading", {
        name: "Correlation and structural breaks (causal)",
      }),
    ).toBeVisible();
    await expect(
      out.getByRole("heading", { name: /^Performance by regime/ }),
    ).toBeVisible();
    await expect(
      out.getByRole("table", {
        name: "Portfolio returns by volatility regime",
      }),
    ).toBeVisible();
    // Each volatility bucket is listed.
    for (const regime of ["Low", "Normal", "Elevated"])
      await expect(
        out
          .getByRole("table", {
            name: "Portfolio returns by volatility regime",
          })
          .getByRole("cell", { name: regime, exact: true }),
      ).toBeVisible();

    // Conditioned on a saved backtest: its own regime table appears.
    await form
      .getByLabel("Condition a strategy (optional)")
      .selectOption("backtest:" + ids.backtest_id);
    await form.getByRole("button", { name: "Diagnose regimes" }).click();
    await expect(
      out.getByRole("table", { name: "Strategy returns by volatility regime" }),
    ).toBeVisible({ timeout: 60000 });
    await expect(
      out.getByRole("table", { name: "Strategy returns by trend regime" }),
    ).toBeVisible();
  });

  test("forecast comparison scores the baselines, and Kronos says why it is not scored", async ({
    page,
  }) => {
    test.setTimeout(180000);
    const ids = await seed(page);
    await page.goto("/#tools/forecast-compare");
    const form = page.getByRole("form", { name: "Forecast comparison" });
    await form.getByLabel("Price history").selectOption(ids.dataset_id);
    await form.getByLabel("Symbol").selectOption("AAPL");
    await form.getByLabel("Include Kronos").check();
    await form.getByRole("button", { name: "Compare forecasts" }).click();
    const out = result(page);
    await expect(out).toBeVisible({ timeout: 90000 });
    await expect(
      out.getByRole("region", { name: "What stands out" }),
    ).toBeVisible();
    await expect(stat(out, "Symbol")).toHaveText("AAPL");
    const board = out.getByRole("table", {
      name: "Models ranked by continuous ranked probability score",
    });
    await expect(board).toBeVisible();
    for (const header of [
      "CRPS",
      "MAE",
      "RMSE",
      "MASE",
      "90% coverage",
      "Calibration ratio",
      "DM p-value vs naive",
    ])
      await expect(board.locator("thead")).toContainText(header);
    const lines = board.locator("tbody tr");
    expect(await lines.count()).toBeGreaterThanOrEqual(3);
    // The naive random walk is the baseline everything else is tested against.
    await expect(
      board.locator("tbody tr").filter({ hasText: "Baseline" }),
    ).toHaveCount(1);
    // The first origin is in early 2024, before Kronos' evaluation window opens.
    await expect(out.getByRole("heading", { name: "Kronos" })).toBeVisible();
    await expect(out).toContainText("Blocked pretraining cutoff");
  });

  test("P&L and factor attribution reconciles gross, costs and net", async ({
    page,
  }) => {
    test.setTimeout(180000);
    const ids = await seed(page);
    await page.goto("/#tools/portfolio-attribution");
    const form = page.getByRole("form", { name: "P&L and factor attribution" });
    await form
      .getByLabel("Saved backtest or paper account")
      .selectOption("backtest:" + ids.backtest_id);
    await form.getByRole("button", { name: "Attribute performance" }).click();
    const out = result(page);
    await expect(out).toBeVisible({ timeout: 90000 });
    await expect(
      out.getByRole("region", { name: "What stands out" }),
    ).toBeVisible();

    // Gross P&L minus costs is the net P&L, to the cent shown.
    const line = (await out.locator(".lab-equation").innerText()).replace(
      /\s+/g,
      " ",
    );
    const match = line.match(
      /Gross P&L (-?\$[\d,.]+) − Costs (-?\$[\d,.]+) = Net P&L (-?\$[\d,.]+)/,
    );
    expect(match, line).not.toBeNull();
    const money = (s: string) => Number(s.replace(/[$,]/g, ""));
    const [gross, costs, net] = [match![1], match![2], match![3]].map(money);
    expect(Math.abs(gross - costs - net)).toBeLessThan(0.021);
    await expect(out.locator(".status-pill").first()).toHaveText("Reconciled");
    await expect(out).toContainText("Reconciliation error");

    // The per-symbol table lists what the strategy traded.
    const symbols = out.getByRole("table", { name: "Net P&L by symbol" });
    await expect(symbols).toContainText("AAPL");
    await expect(symbols).toContainText("MSFT");

    // Brinson-Fachler effects and the trading residual.
    await expect(
      out.getByRole("heading", { name: "Brinson-Fachler active attribution" }),
    ).toBeVisible();
    for (const name of ["Allocation", "Selection", "Interaction"])
      await expect(stat(out, name)).toBeVisible();
    await expect(stat(out, "Trading and timing residual")).toBeVisible();

    // HAC regressions, with the proxy disclosure.
    await expect(
      out.getByRole("heading", {
        name: "Benchmark regression (Newey-West HAC)",
      }),
    ).toBeVisible();
    await expect(
      out.getByRole("heading", { name: "Multi-factor proxy attribution" }),
    ).toBeVisible();
    await expect(out.locator(".lab-note").first()).toContainText(
      /proxy|proxies/i,
    );
    await readableOnPhone(page);
  });

  test("the anomaly scanner is read-only and controls the false discovery rate", async ({
    page,
  }) => {
    test.setTimeout(120000);
    const ids = await seed(page);
    await page.goto("/#tools/anomaly-scan");
    const form = page.getByRole("form", { name: "Anomaly scanner" });
    await form.getByLabel("Price history").selectOption(ids.dataset_id);
    await form.getByRole("button", { name: "Scan for anomalies" }).click();
    const out = result(page);
    await expect(out).toBeVisible({ timeout: 60000 });
    await expect(out.getByRole("note")).toHaveText(
      "Read-only — no strategy or risk limits changed",
    );
    await expect(out.locator(".lab-note").first()).toContainText(
      "Benjamini-Hochberg",
    );
    const tests = Number(
      (await stat(out, "Tests run").innerText()).replace(/,/g, ""),
    );
    expect(tests).toBeGreaterThan(0);
    await expect(stat(out, "FDR q")).toHaveText("0.10");
    await expect(stat(out, "Suppressed by FDR")).toBeVisible();
    await expect(
      out.getByRole("heading", { name: "Findings that survived FDR control" }),
    ).toBeVisible();
    await expect(
      out.getByRole("heading", { name: "Near misses" }),
    ).toBeVisible();
    // Findings (or the empty line) and near misses are always accounted for.
    await expect(
      out
        .getByRole("table", {
          name: "The most surprising tests that did not survive",
        })
        .or(out.getByText("No near misses.")),
    ).toBeVisible();
    await readableOnPhone(page);
  });

  test("an anomaly_summary monitor is created, checked and removed in Settings", async ({
    page,
  }) => {
    test.setTimeout(120000);
    const ids = await seed(page);
    await page.goto("/#settings");
    const section = page.locator("section", {
      has: page.getByRole("heading", { name: "Statistical monitors" }),
    });
    await expect(section).toBeVisible();
    await section.getByLabel("What to watch").selectOption("anomaly_summary");
    // The kind sets its own rule: a false discovery rate, 0.10 to start.
    await expect(section.getByLabel("False discovery rate (q)")).toHaveValue(
      "0.10",
    );
    await expect(section.getByLabel("Check schedule")).toHaveValue("60");
    // The history is optional: leaving it blank scans the newest saved history.
    await expect(
      section.getByLabel("Price history scope (optional)"),
    ).toHaveValue("");
    await section
      .getByLabel("Price history scope (optional)")
      .selectOption(ids.dataset_id);
    await section.getByLabel("Symbols (optional)").fill("aapl, msft");
    await section.getByLabel("Name (optional)").fill("E2E anomaly watch");
    await section.getByRole("button", { name: "Add monitor" }).click();

    const card = section
      .locator("li.monitor-card")
      .filter({ hasText: "E2E anomaly watch" });
    await expect(card).toBeVisible();
    await expect(card).toContainText("Anomaly summary");
    await expect(card).toContainText("AAPL, MSFT");
    await expect(card).toContainText("Alert when findings survive FDR q = 0.1");
    await expect(card).toContainText("Every hour");

    // Check now runs the real scan and leaves a trace.
    await card.getByRole("button", { name: /Check now/ }).click();
    await expect(card.locator("details.monitor-trace")).toBeVisible();
    await card.locator("details.monitor-trace > summary").click();
    await expect(card.locator("details.monitor-trace li")).toHaveCount(1);
    await expect(card.locator("details.monitor-trace li")).toContainText(
      /tests survived BH-FDR q=0\.1|survived/,
    );

    // The quiet-hours option is on for this kind.
    await card.getByRole("button", { name: /^Edit/ }).click();
    await expect(card.getByLabel("Respect quiet hours")).toBeChecked();
    await card.getByRole("button", { name: "Close edit" }).click();

    await card.getByRole("button", { name: /^Remove/ }).click();
    await card.getByRole("button", { name: /Yes, remove/ }).click();
    await expect(card).toHaveCount(0);
  });
  for (const theme of ["light", "dark"] as const)
    test(`every lab result has AA contrast and a readable size (${theme})`, async ({
      page,
    }) => {
      test.setTimeout(180000);
      const ids = await seed(page);
      await page.addInitScript(
        (t) => localStorage.setItem("quantara-theme", t),
        theme,
      );
      const runs: [string, string, string][] = [
        ["regime-diagnostics", "Regime diagnostics", "Diagnose regimes"],
        [
          "portfolio-attribution",
          "P&L and factor attribution",
          "Attribute performance",
        ],
        ["anomaly-scan", "Anomaly scanner", "Scan for anomalies"],
        ["forecast-compare", "Forecast comparison", "Compare forecasts"],
      ];
      for (const [tool, formName, button] of runs) {
        await page.goto("/#tools/" + tool);
        const form = page.getByRole("form", { name: formName });
        if (tool === "portfolio-attribution")
          await form
            .getByLabel("Saved backtest or paper account")
            .selectOption("backtest:" + ids.backtest_id);
        else
          await form.getByLabel("Price history").selectOption(ids.dataset_id);
        await form.getByRole("button", { name: button }).click();
        await expect(result(page)).toBeVisible({ timeout: 90000 });
        await page.waitForTimeout(400);
        expect(await weakContrast(page), tool).toEqual([]);
      }
      // The journal, with its audit, holdouts and experiments on the page.
      await page.goto("/#tools/experiment-journal");
      const audit = page.getByRole("form", { name: "Point-in-time audit" });
      await audit.getByLabel("Price history").selectOption(ids.dataset_id);
      await audit.getByRole("button", { name: "Run PIT audit" }).click();
      await expect(page.getByLabel("Point-in-time audit result")).toBeVisible();
      await page.waitForTimeout(400);
      expect(await weakContrast(page), "experiment-journal").toEqual([]);
    });
});
