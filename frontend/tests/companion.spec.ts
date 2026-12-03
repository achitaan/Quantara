import { test, expect, openWorkspace, openAction, goToday } from "./fixtures";

test("the alpine marmot renders and the mobile reduced-motion portrait keeps the composer available", async ({
  page,
}) => {
  await page.route("**/api/companion/timeline*", (r) =>
    r.fulfill({ json: { entries: [], before: null } }),
  );
  await page.setViewportSize({ width: 1440, height: 900 });
  await openWorkspace(page);
  // The sidebar marmot is a button holding the figure; the figure is decoration.
  const marmot = page.locator(".mascot-stage .marmot-view");
  await expect(marmot).toHaveAttribute("data-renderer", "3d", {
    timeout: 20000,
  });
  await expect(
    page.getByRole("heading", { name: "What are we researching?" }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: /Quantara.s marmot/ }),
  ).toBeVisible();
  await page.screenshot({ path: "../runtime/companion-welcome.png" });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(marmot).toHaveAttribute("data-renderer", "portrait");
  await expect(marmot.locator("img")).toHaveJSProperty("complete", true);
  expect(
    await marmot
      .locator("img")
      .evaluate((el: HTMLImageElement) => el.naturalWidth),
  ).toBeGreaterThan(0);
  await page.getByLabel("Message Quantara").focus();
  await expect(page.getByLabel("Message Quantara")).toBeInViewport();
  await page.screenshot({ path: "../runtime/companion-mobile.png" });
});

test("a saved preference, its correction and its removal survive navigation and reload", async ({
  page,
}) => {
  await openWorkspace(page);
  await openAction(page, "Edit memory");
  const panel = page.getByRole("region", { name: "Edit memory" });
  await panel
    .getByLabel("Preference", { exact: true })
    .fill("Browser fixture currency");
  await panel.getByLabel("Value", { exact: true }).fill("USD");
  await panel.getByRole("button", { name: "Save preference" }).click();
  const item = panel
    .locator(".field-item")
    .filter({ hasText: "Browser fixture currency" });
  await item.getByRole("button", { name: "Edit" }).click();
  await panel.getByLabel("Value", { exact: true }).fill("CAD");
  await panel.getByRole("button", { name: "Save preference" }).click();
  await expect(item).toContainText("CAD");
  await page.reload();
  await openAction(page, "Edit memory");
  await expect(item).toContainText("CAD");
  await item.getByRole("button", { name: "Forget" }).click();
  await expect(item).toHaveCount(0);
});

test("an imported dataset and a backtest result can be inspected again in the same chat", async ({
  page,
}) => {
  await openWorkspace(page);
  await page.request.post("/api/demo", { data: {} });
  await page.reload();
  const markets = await (await page.request.get("/api/market")).json();
  const sample = await (
    await page.request.get("/api/market/" + markets[0].id)
  ).json();
  const columns = [
    "timestamp",
    "symbol",
    "open",
    "high",
    "low",
    "close",
    "volume",
  ];
  const csv = [
    columns.join(","),
    ...sample.bars.map((bar: Record<string, unknown>) =>
      columns.map((c) => bar[c]).join(","),
    ),
  ].join("\n");
  await openAction(page, "Import price history");
  await page
    .getByLabel("Dataset name", { exact: true })
    .fill("Imported browser fixture");
  await page.getByLabel("Bar CSV").setInputFiles({
    name: "fixture.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(csv),
  });
  await page.getByRole("button", { name: "Validate and import" }).click();
  await expect(
    page.getByRole("heading", { name: "Recorded result" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Browse saved datasets" }).click();
  await expect(
    page.getByRole("cell", { name: "Imported browser fixture" }),
  ).toBeVisible();
  await openAction(page, "Run a backtest");
  await page
    .getByRole("combobox", { name: "History", exact: true })
    .selectOption({ label: "Imported browser fixture" });
  await page.getByRole("button", { name: "Run simulation" }).click();
  await expect(
    page.getByText("Simulation complete", { exact: false }),
  ).toBeVisible({ timeout: 30000 });
  await page.reload();
  await goToday(page);
  const result = page
    .locator("li.msg[data-role='action']")
    .filter({ hasText: "Backtest completed." })
    .last();
  await result.getByText("Inspect recorded result").click();
  await expect(result.getByText("Trade log", { exact: false })).toBeVisible();
  await expect(
    result.getByRole("link", { name: "Download trades CSV" }),
  ).toBeVisible();
  await expect(result.getByRole("img").first()).toBeVisible();
});

test("keyboard tool search, group browsing and dismissal preserve the chat draft", async ({
  page,
}) => {
  await page.route("**/api/companion/timeline*", (r) =>
    r.fulfill({ json: { entries: [], before: null } }),
  );
  await openWorkspace(page);
  const draft = page.getByRole("textbox", { name: "Message Quantara" });
  const tools = page.getByRole("button", { name: "Tools", exact: true });
  await draft.focus();
  await draft.press("/");
  const picker = page.getByRole("dialog", { name: "Research tools" });
  const search = picker.getByRole("searchbox");
  await expect(search).toBeFocused();
  await search.fill("missing-tool-xyz");
  await expect(picker.getByRole("status")).toContainText("No tools match");
  await picker.getByRole("button", { name: "Clear search" }).click();
  await picker.getByRole("button", { name: "Planning", exact: true }).click();
  await expect(
    picker.getByRole("button", { name: "Forecast cash flow", exact: true }),
  ).toBeVisible();
  await page.screenshot({ path: "../runtime/research-tools-desktop.png" });
  await page.keyboard.press("Escape");
  await expect(draft).toBeFocused();
  await draft.fill("Compare this with last month");
  await tools.click();
  await search.fill("historical bars csv");
  await search.press("Enter");
  const card = page.getByRole("region", {
    name: "Import price history",
    exact: true,
  });
  await expect(
    card.getByRole("heading", { name: "Import price history" }),
  ).toBeFocused();
  await expect(card.getByLabel("Bar CSV")).toBeVisible();
  await expect(page.getByLabel("Watchlist symbols")).toHaveCount(0);
  await card.getByRole("button", { name: "Close tool" }).click();
  await expect(draft).toBeFocused();
  await expect(draft).toHaveValue("Compare this with last month");
  await page.setViewportSize({ width: 360, height: 740 });
  await tools.click();
  await picker
    .getByRole("combobox", { name: "Browse" })
    .selectOption("Markets");
  await expect(
    picker.getByRole("button", { name: "Edit watchlist", exact: true }),
  ).toBeVisible();
  await page.screenshot({ path: "../runtime/research-tools-mobile.png" });
  await page.keyboard.press("Escape");
  await expect(tools).toBeFocused();
  await expect(page).toHaveURL(/\/#today$/);
});
test("specific chat tool links and previously saved action links both open their tool", async ({
  page,
}) => {
  const entries = [
    {
      id: 1,
      key: "legacy",
      role: "assistant",
      content: "Your portfolio.",
      meta: { open_action: "Portfolio" },
    },
    {
      id: 2,
      key: "current",
      role: "assistant",
      content: "Import the ledger.",
      meta: { open_action: "Portfolio", tool_id: "ledger" },
    },
  ];
  await page.route("**/api/companion/timeline*", (r) =>
    r.fulfill({
      json: {
        entries: new URL(r.request().url()).searchParams.has("after")
          ? []
          : entries,
        before: null,
      },
    }),
  );
  await openWorkspace(page);
  await page
    .locator("#entry-2")
    .getByRole("button", { name: "Manage transactions" })
    .click();
  await expect(
    page.getByRole("region", { name: "Manage transactions" }),
  ).toBeVisible();
  // Each tool has its own address, so the back button returns to the entries.
  await page.goBack();
  await page
    .locator("#entry-1")
    .getByRole("button", { name: "View holdings" })
    .click();
  await expect(
    page.getByRole("region", { name: "View holdings" }),
  ).toBeVisible();
  await expect(
    page.getByRole("region", { name: "Manage transactions" }),
  ).toHaveCount(0);
});

test("catch-up posts a cited recap into the conversation without replacing the draft", async ({
  page,
}) => {
  const demo = await (
    await page.request.post("/api/demo", { data: {} })
  ).json();
  const run = await (
    await page.request.post("/api/backtests", {
      data: { dataset_id: demo.dataset_id, strategy_id: demo.strategy_id },
    })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get("/api/jobs/" + run.id)).json()).status,
    )
    .toBe("complete");
  await openWorkspace(page);
  const draft = page.getByLabel("Message Quantara");
  await draft.fill("My next question is about risk.");
  await openAction(page, "Catch me up");
  const recap = page
    .locator("li.msg[data-role='assistant']")
    .filter({ hasText: "completed tool run" })
    .last();
  await expect(recap).toBeVisible({ timeout: 15000 });
  await expect(draft).toHaveValue("My next question is about risk.");
  await recap.getByRole("link", { name: "Source 1", exact: true }).click();
  const original = recap.locator("details[open]").first();
  await expect(original).toContainText("Backtest completed.");
  await original.getByText("Inspect recorded result", { exact: true }).click();
  await expect(
    original.getByRole("img", { name: "Portfolio equity", exact: true }),
  ).toBeVisible();
  await page.reload();
  await expect(recap).toBeVisible();
});

test("a market watch proposed in chat carries its inputs into the tool", async ({
  page,
}) => {
  await openWorkspace(page);
  await page
    .getByLabel("Message Quantara")
    .fill("Let me know if QQQ rises 4.75%.");
  await page.getByRole("button", { name: "Send message" }).click();
  const proposal = page
    .locator("li.msg[data-role='assistant']")
    .filter({ hasText: "Review the trigger below" })
    .last();
  await proposal.getByRole("button", { name: "Set a market watch" }).click();
  const form = page.getByRole("region", { name: "Set a market watch" });
  await expect(form.getByLabel("Symbol", { exact: true })).toHaveValue("QQQ");
  await expect(form.getByLabel("Trigger")).toHaveValue("above");
  await expect(form.getByLabel("Move (%)")).toHaveValue("4.75");
  await form.getByRole("button", { name: "Create watch" }).click();
  await expect(
    form.locator(".field-item").filter({ hasText: "QQQ" }),
  ).toContainText("above 4.75%");
});
