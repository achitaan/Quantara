import {
  expect,
  test,
  openAction,
  openWorkspace,
  signIn,
  goTo,
} from "./fixtures";

test("import, analyze, simulate, paper trade, forecast, research and explain", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await signIn(page);
  await openAction(page, "Load research demo");
  await page.getByRole("button", { name: "Load demo data" }).click();
  await expect(
    page.getByRole("heading", { name: "Recorded result" }),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "View holdings", exact: true })
    .click();
  await expect(page.locator(".holdings-table")).toContainText("AAPL");
  await page.screenshot({ path: "../runtime/overview.png", fullPage: true });
  await openAction(page, "Edit watchlist");
  await page
    .getByRole("textbox", { name: "Watchlist symbols", exact: true })
    .fill("AAPL,MSFT");
  await page
    .getByRole("button", { name: "Save watchlist", exact: true })
    .click();
  await expect(
    page.getByRole("textbox", { name: "Watchlist symbols", exact: true }),
  ).toHaveValue("AAPL,MSFT");
  await expect
    .poll(
      async () =>
        (await (await page.request.get("/api/settings")).json()).watchlist,
    )
    .toEqual(["AAPL", "MSFT"]);
  await openAction(page, "Analyze portfolio risk");
  await page.getByRole("button", { name: "Run analysis", exact: true }).click();
  await expect(page.locator(".result")).toContainText("historical_var", {
    timeout: 30000,
  });
  await page
    .getByRole("combobox", { name: "Analysis", exact: true })
    .selectOption("optimize");
  await page
    .getByRole("combobox", { name: "Allocation method", exact: true })
    .selectOption("risk_parity");
  await page.getByRole("button", { name: "Run analysis", exact: true }).click();
  await expect(page.locator(".result")).toContainText("weights", {
    timeout: 30000,
  });
  await openAction(page, "Run a backtest");
  await page.getByRole("button", { name: "Run simulation" }).click();
  await expect(
    page.getByText("Simulation complete", { exact: false }),
  ).toBeVisible({ timeout: 30000 });
  await expect(page.locator(".result")).toContainText("dataset_version", {
    timeout: 30000,
  });
  await expect(
    page.getByRole("heading", { name: "Simulation results", exact: true }),
  ).toBeInViewport();
  await expect(
    page.getByText("Solid line: strategy · Dashed line: benchmark"),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Saved experiments" }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Run simulation" }),
  ).toBeEnabled();
  await page.screenshot({ path: "../runtime/simulator.png", fullPage: true });
  await page.getByRole("button", { name: "Drawdown", exact: true }).click();
  await expect(
    page.getByRole("img", { name: "Drawdown from previous peak", exact: true }),
  ).toBeVisible();
  await page.getByRole("slider", { name: "Inspect data point" }).press("Home");
  await expect(page.locator(".research-chart .metric-strip")).toContainText(
    "0.00%",
  );
  await page
    .getByRole("button", { name: "Portfolio value", exact: true })
    .click();
  await openAction(page, "Create a paper account");
  await page
    .getByRole("button", { name: "Create account", exact: true })
    .click();
  await page.getByRole("button", { name: "Manage paper accounts" }).click();
  const paper = page.locator(".panel").filter({
    has: page.getByRole("heading", {
      name: "Strategy paper account",
      exact: true,
    }),
  });
  await paper.getByRole("button", { name: "Start", exact: true }).click();
  await paper
    .getByRole("button", { name: "Replay 20 bars", exact: true })
    .click();
  await expect(page.locator(".result")).toContainText('"steps": 20', {
    timeout: 30000,
  });
  await openAction(page, "Import cash flow");
  await page
    .getByRole("button", { name: "Load synthetic cash-flow fixture" })
    .click();
  await openAction(page, "Forecast cash flow");
  await page
    .getByRole("button", { name: "Forecast cash flow", exact: true })
    .click();
  await expect(page.locator(".result")).toContainText("shortfall_alerts", {
    timeout: 30000,
  });
  await openAction(page, "Research Canadian tax");
  await page.getByRole("button", { name: "Research tax positions" }).click();
  await expect(page.locator(".result")).toContainText("harvesting_proposals", {
    timeout: 30000,
  });
  await goTo(page, "Today");
  const replies = page.locator(".message.assistant:not(.streaming-reply)");
  const priorReplyCount = await replies.count();
  await page
    .getByLabel("Message Quantara")
    .fill("Explain the recorded simulation and its limitations.");
  await page.getByRole("button", { name: "Send message" }).click();
  await expect(replies).toHaveCount(priorReplyCount + 1, { timeout: 30000 });
  // The activity feed lists the newest entry first.
  await expect(replies.first()).toContainText("calculations run independently");
  expect(errors).toEqual([]);
});

test("training charts expose recorded rewards and untouched test comparisons", async ({
  page,
}) => {
  test.skip(
    process.env.QUANTARA_MODEL_TESTS !== "1",
    "Real training requires the optional local model runtime.",
  );
  await openWorkspace(page);
  await page.request.post("/api/demo", { data: {} });
  await page.getByLabel("Account menu", { exact: true }).click();
  await page.getByRole("button", { name: /Refresh/ }).click();
  await openAction(page, "Train a policy");
  await page
    .getByRole("spinbutton", { name: "Training steps", exact: true })
    .fill("384");
  await page
    .getByRole("button", { name: "Train and evaluate", exact: true })
    .click();
  await expect(
    page.getByRole("img", { name: "Held-out portfolio value", exact: true }),
  ).toBeVisible({ timeout: 60000 });
  await expect(
    page.getByRole("img", { name: "Training reward", exact: true }),
  ).toBeVisible();
  const panel = page.locator(".panel").filter({
    has: page.getByRole("heading", {
      name: "Training and evaluation charts",
      exact: true,
    }),
  });
  await expect(panel).toContainText(
    "Training reward is not held-out performance",
  );
  await expect(panel).toContainText("Benchmark (before costs)");
  await expect(
    panel.getByRole("button", { name: "Trained policy", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  await panel.getByRole("slider").first().press("Home");
  await expect(panel.locator(".chart-title span").first()).toHaveText(
    "Step 100",
  );
  await panel
    .getByRole("button", { name: "Episode returns", exact: true })
    .click();
  await expect(
    panel.getByRole("img", { name: "Training episode returns", exact: true }),
  ).toBeVisible();
  await page.screenshot({
    path: "../runtime/training-charts.png",
    fullPage: true,
  });
});

test("mobile navigation and safe text rendering", async ({ page }) => {
  // The phone gets a bottom tab bar; each screen reaches the same content.
  await page.setViewportSize({ width: 390, height: 844 });
  await openWorkspace(page);
  const nav = page.getByRole("navigation", { name: "Workspace", exact: true });
  const bar = await nav.boundingBox();
  expect(bar!.y + bar!.height).toBeGreaterThan(844 - 4);
  expect(bar!.y).toBeGreaterThan(844 / 2);
  await goTo(page, "Tools");
  await expect(
    page.getByRole("heading", { name: "Everything I can do for you." }),
  ).toBeVisible();
  await expect(nav.getByRole("link", { name: "Tools" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  await goTo(page, "Today");
  await expect(page.getByLabel("Message Quantara")).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBeTruthy();
  await page.screenshot({ path: "../runtime/mobile.png", fullPage: true });
});

test("appearance persists across reloads and preserves the watchlist", async ({
  page,
}) => {
  await openWorkspace(page);
  await page.getByLabel("Account menu", { exact: true }).click();
  await expect(
    page.getByRole("button", { name: /Switch to (light|dark) mode/ }),
  ).toBeEnabled();
  const before = (await (await page.request.get("/api/settings")).json())
    .watchlist;
  const light = page.getByRole("button", { name: "Switch to light mode" });
  if (await light.isVisible()) await light.click();
  await expect
    .poll(
      async () =>
        (await (await page.request.get("/api/settings")).json()).theme,
    )
    .toBe("light");
  await page.screenshot({
    path: "../runtime/current-light.png",
    fullPage: true,
  });
  await page.getByRole("button", { name: "Switch to dark mode" }).click();
  await expect
    .poll(
      async () =>
        (await (await page.request.get("/api/settings")).json()).theme,
    )
    .toBe("dark");
  await page.screenshot({
    path: "../runtime/current-dark.png",
    fullPage: true,
  });
  await page.reload();
  await expect(page.getByLabel("Message Quantara")).toBeVisible();
  await page.getByLabel("Account menu", { exact: true }).click();
  await expect(
    page.getByRole("button", { name: "Switch to light mode" }),
  ).toBeVisible();
  expect(
    (await (await page.request.get("/api/settings")).json()).watchlist,
  ).toEqual(before);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("button", { name: "Switch to light mode" }).click();
  await expect
    .poll(
      async () =>
        (await (await page.request.get("/api/settings")).json()).theme,
    )
    .toBe("light");
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBeTruthy();
  await page.screenshot({
    path: "../runtime/current-theme-mobile.png",
    fullPage: true,
  });
});
