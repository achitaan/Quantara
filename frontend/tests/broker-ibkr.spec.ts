import { test, expect } from "./fixtures";
import type { Locator, Page, Route } from "@playwright/test";

/**
 * The IBKR Canada broker panel at the foot of `#bot`. The first test runs
 * against the real API with no gateway listening (the e2e API points at the
 * default https://127.0.0.1:5000, where nothing runs), so the offline path,
 * caps, proposals, the kill switch (with its unverified sweep) and dismissal
 * are all real. The second mocks a signed-in gateway to exercise pinned
 * approval, the live two-step confirmation with the Quantara password, and
 * cancellation through "cancelling" to a sync. The next pins an `unknown`
 * order first (check only, never approve or dismiss) and walks an IBKR
 * warning through "Confirm IBKR warnings & send". Another holds the open
 * panel to the soft-design rules. The dry-run test builds an offline plan
 * against the real API and checks it cannot be staged; the last mocks a
 * connected gateway for the CRA superficial-loss shield, execution sync, the
 * slippage drift alert and staging, and holds them to the same rules.
 */

type Order = {
  id: string;
  symbol: string;
  side: "BUY" | "SELL";
  quantity: number;
  order_type: "LMT" | "MKT";
  limit_price?: number | null;
  estimated_price?: number | null;
  tif: string;
  currency: string;
  note: string;
  status: string;
  c_oid: string;
  estimated_notional: number | null;
  preflight_warnings: string[];
  last_error: string | null;
  broker_order_id: string | null;
  broker_status: string | null;
  environment: string;
  account_id: string | null;
  submitted_at?: string | null;
  warnings?: string[];
  filled_qty?: number | null;
  avg_fill_price?: number | null;
};

async function openBroker(page: Page) {
  const panel = page.getByRole("region", { name: "IBKR Canada broker" });
  await expect(panel).toBeVisible();
  const summary = panel.locator("summary", { hasText: "Broker (IBKR Canada)" });
  await summary.scrollIntoViewIfNeeded();
  await summary.click();
  await expect(panel.locator("details")).toHaveAttribute("open", "");
  await expect(panel.getByRole("list", { name: "Broker state" })).toBeVisible({
    timeout: 20000,
  });
  return panel;
}

const pendingList = (panel: Locator) =>
  panel.getByRole("list", { name: "Pending approvals" });
const recentList = (panel: Locator) =>
  panel.getByRole("list", { name: "Recent orders" });

test("the broker panel works against the real API with the gateway offline", async ({
  page,
}) => {
  test.setTimeout(120000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const approvals: string[] = [];
  page.on("request", (r) => {
    if (/\/api\/broker\/orders\/[^/]+\/approve$/.test(new URL(r.url()).pathname))
      approvals.push(r.url());
  });
  // Collapsed, the panel makes no broker calls.
  const brokerCalls: string[] = [];
  page.on("request", (r) => {
    if (new URL(r.url()).pathname.startsWith("/api/broker/")) brokerCalls.push(r.url());
  });

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/#bot");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Bot");
  await page.waitForTimeout(400);
  expect(brokerCalls).toEqual([]);

  const snapshotRequest = page.waitForRequest(
    (r) => r.method() === "GET" && new URL(r.url()).pathname === "/api/broker/snapshot",
  );
  const panel = await openBroker(page);
  await snapshotRequest;
  const state = panel.getByRole("list", { name: "Broker state" });
  await expect(state).toContainText("Gateway offline");
  await expect(state).toContainText("Paper (DU)");
  await expect(state).toContainText("Live locked");
  await expect(
    panel.getByText("Start IBKR Client Portal Gateway at https://127.0.0.1:5000 to connect."),
  ).toBeVisible();

  // Safety caps: saved through PUT broker/config, symbols trimmed and uppercased.
  await panel.getByLabel("Account ID", { exact: true }).fill("DU123456");
  await panel.getByRole("combobox", { name: "Environment", exact: true }).selectOption("paper");
  await panel.getByLabel("Max order notional", { exact: true }).fill("2500");
  await panel.getByLabel("Allowed symbols", { exact: true }).fill(" xiu.to,  SPY ");
  const put = page.waitForRequest(
    (r) => r.method() === "PUT" && new URL(r.url()).pathname === "/api/broker/config",
  );
  await panel.getByRole("button", { name: "Save safety caps" }).click();
  const sentCaps = (await put).postDataJSON() as Record<string, unknown>;
  expect(sentCaps.account_id).toBe("DU123456");
  expect(sentCaps.allowed_symbols).toEqual(["XIU.TO", "SPY"]);
  expect(sentCaps.max_order_notional).toBe(2500);
  await expect(panel.getByRole("status").filter({ hasText: "Safety caps saved." })).toBeVisible();

  // Persisted: a fresh load shows what the server saved (symbols come back sorted).
  await page.reload();
  const again = await openBroker(page);
  await expect(again.getByLabel("Account ID", { exact: true })).toHaveValue("DU123456");
  await expect(again.getByLabel("Max order notional", { exact: true })).toHaveValue("2500");
  await expect(again.getByLabel("Allowed symbols", { exact: true })).toHaveValue(
    "SPY, XIU.TO",
  );
  await expect(again.getByRole("combobox", { name: "Environment", exact: true })).toHaveValue("paper");

  // Propose BUY 10 XIU.TO @ 35.00 CAD: saved for approval and not sent.
  await expect(
    again.getByText("Proposals are saved for approval and never sent automatically."),
  ).toBeVisible();
  await again.getByLabel("Symbol", { exact: true }).fill("XIU.TO");
  await again.getByRole("combobox", { name: "Side", exact: true }).selectOption("BUY");
  await again.getByLabel("Quantity", { exact: true }).fill("10");
  await again.getByRole("combobox", { name: "Order type", exact: true }).selectOption("LMT");
  await again.getByLabel("Limit price", { exact: true }).fill("35.00");
  await again.getByRole("combobox", { name: "Currency", exact: true }).selectOption("CAD");
  await again.getByRole("combobox", { name: "Time in force", exact: true }).selectOption("DAY");
  const note = "e2e " + Date.now().toString(36);
  await again.getByLabel("Note", { exact: true }).fill(note);
  const proposed = page.waitForResponse(
    (r) =>
      r.request().method() === "POST" &&
      new URL(r.url()).pathname === "/api/broker/orders/propose",
  );
  await again.getByRole("button", { name: "Propose order" }).click();
  const response = await proposed;
  expect(response.ok()).toBeTruthy();
  const order = (await response.json()) as Order;
  expect(order.status).toBe("pending_approval");
  expect(order.limit_price).toBe(35);
  const item = pendingList(again).getByRole("listitem").filter({ hasText: note });
  await expect(item).toHaveCount(1);
  await expect(item).toContainText("10 XIU.TO");
  await expect(item).toContainText("Pending approval");
  await expect(item).toContainText(order.c_oid);
  await expect(item).toContainText("350.00 CAD");
  // The approval is pinned to the account and environment shown on the card.
  await expect(item).toContainText("Account DU123456 · Paper");
  const saved = (
    (await (await page.request.get("/api/broker/orders")).json()) as Order[]
  ).find((o) => o.id === order.id)!;
  expect(saved.status).toBe("pending_approval");
  expect(saved.broker_order_id).toBeNull();
  expect(saved.submitted_at ?? null).toBeNull();
  expect(approvals).toEqual([]);

  // The broker kill switch: on, then released. With no gateway the sweep of open
  // IBKR orders cannot be verified, and the panel says so.
  await again.getByRole("button", { name: "Broker kill switch", exact: true }).click();
  const brokerState = again.getByRole("list", { name: "Broker state" });
  await expect(brokerState).toContainText("Broker kill switch on");
  await expect(
    again.getByText("New buys are blocked; sells remain allowed.", { exact: false }),
  ).toBeVisible();
  await expect(again.getByRole("status").filter({ hasText: "Broker kill switch engaged." })).toBeVisible();
  const sweepAlert = again.getByRole("alert").filter({
    hasText:
      "Broker kill switch is on, but open IBKR orders could not be verified — check IBKR directly.",
  });
  await expect(sweepAlert).toBeVisible();
  await again.getByRole("button", { name: "Release kill switch", exact: true }).click();
  await expect(brokerState).not.toContainText("Broker kill switch on");
  await expect(sweepAlert).toHaveCount(0);
  await expect(
    again.getByRole("button", { name: "Broker kill switch", exact: true }),
  ).toBeVisible();

  // Dismiss: the order leaves pending approvals and nothing was sent.
  await item.getByRole("button", { name: "Dismiss", exact: true }).click();
  await expect(
    pendingList(again).getByRole("listitem").filter({ hasText: note }),
  ).toHaveCount(0);
  await expect(
    recentList(again).getByRole("listitem").filter({ hasText: "XIU.TO" }).first(),
  ).toContainText("Dismissed");
  const dismissed = (
    (await (await page.request.get("/api/broker/orders")).json()) as Order[]
  ).find((o) => o.id === order.id)!;
  expect(dismissed.status).toBe("dismissed");
  expect(approvals).toEqual([]);
  expect(errors).toEqual([]);
});

/** A pending order as the API records it. */
function pendingOrder(id: string, overrides: Partial<Order> = {}): Order {
  return {
    id,
    symbol: "XIU.TO",
    side: "BUY",
    quantity: 10,
    order_type: "LMT",
    limit_price: 35,
    estimated_price: null,
    tif: "DAY",
    currency: "CAD",
    note: "",
    status: "pending_approval",
    c_oid: "quantara-" + id.padEnd(20, "0").slice(0, 20),
    estimated_notional: 350,
    preflight_warnings: [],
    last_error: null,
    broker_order_id: null,
    broker_status: null,
    environment: "paper",
    account_id: "DU7654321",
    ...overrides,
  };
}

/** A signed-in IBKR Canada gateway: CAD and USD cash and an XIU.TO position. */
function connectedSnapshot(options: {
  environment: "paper" | "live";
  account: string;
  liveEnabled: boolean;
  killSwitch?: boolean;
  sweepVerified?: boolean;
  orders: Order[];
}) {
  return {
    gateway: {
      reachable: true,
      authenticated: true,
      connected: true,
      competing: false,
      message: null,
      error: null,
    },
    config: {
      account_id: options.account,
      environment: options.environment,
      max_order_notional: 2500,
      max_daily_orders: 10,
      max_daily_notional: 10000,
      allowed_symbols: ["SPY", "XIU.TO"],
      allow_short: false,
      kill_switch: Boolean(options.killSwitch),
      kill_switch_reason: options.killSwitch ? "Operator broker kill switch" : null,
      kill_switch_at: null,
      kill_switch_sweep_verified:
        options.sweepVerified === undefined ? null : options.sweepVerified,
    },
    live_env_enabled: options.liveEnabled,
    accounts: [{ id: options.account, type: "INDIVIDUAL", currency: "CAD", title: "Test" }],
    balances: {
      CAD: {
        cashbalance: 25000.5,
        settledcash: 25000.5,
        netliquidationvalue: 31234.56,
        stockmarketvalue: 6234.06,
        currency: "CAD",
      },
      USD: {
        cashbalance: 1200,
        netliquidationvalue: 1200,
        stockmarketvalue: 0,
        currency: "USD",
      },
    },
    positions: [
      {
        conid: 10001,
        symbol: "XIU.TO",
        position: 150,
        mkt_price: 41.56,
        mkt_value: 6234,
        avg_cost: 35.1,
        currency: "CAD",
        unrealized_pnl: 969,
      },
    ],
    open_orders: [],
    orders: options.orders,
    errors: [],
  };
}

test("approval sends at once on paper and needs a second click on live", async ({
  page,
}) => {
  test.setTimeout(120000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const mock = {
    environment: "paper" as "paper" | "live",
    account: "DU7654321",
    orders: [
      pendingOrder("paperorder1"),
      pendingOrder("partial3", {
        symbol: "ZAG.TO",
        quantity: 20,
        limit_price: 14,
        estimated_notional: 280,
        status: "partially_filled",
        broker_order_id: "7003",
        broker_status: "Submitted",
        filled_qty: 8,
        avg_fill_price: 14,
      }),
    ],
  };
  const approved: string[] = [];
  const approveBodies: Record<string, unknown>[] = [];
  const cancelled: string[] = [];
  let syncs = 0;
  await page.route("**/api/broker/snapshot", (route: Route) =>
    route.fulfill({
      json: connectedSnapshot({
        environment: mock.environment,
        account: mock.account,
        liveEnabled: true,
        orders: mock.orders,
      }),
    }),
  );
  await page.route("**/api/broker/orders/*/approve", (route: Route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-2)!;
    approved.push(id);
    approveBodies.push(route.request().postDataJSON() as Record<string, unknown>);
    const found = mock.orders.find((o) => o.id === id)!;
    const sent = {
      ...found,
      status: "submitted",
      broker_order_id: id === "paperorder1" ? "7001" : "8002",
      broker_status: "PreSubmitted",
      submitted_at: new Date().toISOString(),
    };
    mock.orders = mock.orders.map((o) => (o.id === id ? sent : o));
    return route.fulfill({ json: sent });
  });
  // The hardened API answers a cancel with "cancelling" until a sync sees IBKR confirm.
  await page.route("**/api/broker/orders/*/cancel", (route: Route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-2)!;
    cancelled.push(id);
    const found = mock.orders.find((o) => o.id === id)!;
    const done = { ...found, status: "cancelling" };
    mock.orders = mock.orders.map((o) => (o.id === id ? done : o));
    return route.fulfill({ json: done });
  });
  await page.route("**/api/broker/sync", (route: Route) => {
    syncs += 1;
    mock.orders = mock.orders.map((o) =>
      o.status === "cancelling" ? { ...o, status: "cancelled", broker_status: "Cancelled" } : o,
    );
    return route.fulfill({
      json: {
        synced_at: new Date().toISOString(),
        updated_count: 1,
        orders: mock.orders,
        execution_summary: { fills_count: 0 },
      },
    });
  });

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/#bot");
  const panel = await openBroker(page);
  const state = panel.getByRole("list", { name: "Broker state" });
  await expect(state).toContainText("Gateway connected");
  await expect(state).toContainText("Paper (DU)");
  await expect(state).not.toContainText("Live locked");

  // Balances and positions as the gateway reported them.
  const balances = panel.getByRole("region", { name: "Balances", exact: true });
  await expect(balances.locator("tbody tr")).toHaveCount(2);
  const cad = balances.locator("tbody tr").filter({ hasText: "CAD" });
  await expect(cad).toContainText("25,000.50");
  await expect(cad).toContainText("31,234.56");
  const positions = panel.getByRole("region", { name: "IBKR positions" });
  await expect(positions.locator("thead th")).toHaveText([
    "Symbol",
    "Qty",
    "Market value",
    "Currency",
  ]);
  const xiu = positions.locator("tbody tr").filter({ hasText: "XIU.TO" });
  await expect(xiu).toContainText("150");
  await expect(xiu).toContainText("6,234.00");
  await expect(xiu).toContainText("CAD");

  // A partially filled order can be cancelled too.
  const partialItem = recentList(panel).getByRole("listitem").filter({ hasText: "7003" });
  await expect(partialItem).toContainText("Partially filled");
  await expect(partialItem.getByRole("button", { name: "Cancel order" })).toBeVisible();

  // Paper: Approve & send transmits immediately, pinned to the card's account.
  const paperItem = pendingList(panel).getByRole("listitem").filter({ hasText: "XIU.TO" });
  await expect(paperItem).toContainText("Account DU7654321 · Paper");
  const approveRequest = page.waitForRequest(
    (r) =>
      r.method() === "POST" &&
      new URL(r.url()).pathname === "/api/broker/orders/paperorder1/approve",
  );
  await paperItem.getByRole("button", { name: "Approve & send" }).click();
  const paperBody = (await approveRequest).postDataJSON() as Record<string, unknown>;
  expect(paperBody).toEqual({
    expected_account_id: "DU7654321",
    expected_environment: "paper",
    confirm_warnings: false,
  });
  expect(approved).toEqual(["paperorder1"]);
  await expect(panel.getByRole("button", { name: "Confirm live send" })).toHaveCount(0);
  await expect(panel.getByText("No orders are waiting for approval.")).toBeVisible();
  const sentItem = recentList(panel).getByRole("listitem").filter({ hasText: "7001" });
  await expect(sentItem).toContainText("Submitted");
  await expect(sentItem).toContainText("Broker order 7001");

  // Cancel the submitted order at IBKR: it shows Cancelling until a sync confirms it.
  const cancelRequest = page.waitForRequest(
    (r) =>
      r.method() === "POST" &&
      new URL(r.url()).pathname === "/api/broker/orders/paperorder1/cancel",
  );
  await sentItem.getByRole("button", { name: "Cancel order" }).click();
  await cancelRequest;
  expect(cancelled).toEqual(["paperorder1"]);
  await expect(sentItem).toContainText("Cancelling");
  await expect(sentItem.getByRole("button", { name: "Cancel order" })).toHaveCount(0);
  const check = sentItem.getByRole("button", { name: "Check at IBKR" });
  await expect(check).toBeVisible();
  await check.click();
  await expect(sentItem).toContainText("Cancelled");
  await expect(sentItem).not.toContainText("Cancelling");
  expect(syncs).toBe(1);
  await expect(sentItem.getByRole("button", { name: "Check at IBKR" })).toHaveCount(0);

  // Live: the first click only asks; the second needs the Quantara password.
  mock.environment = "live";
  mock.account = "U7654321";
  mock.orders = [
    pendingOrder("liveorder2", {
      symbol: "SPY",
      currency: "USD",
      quantity: 2,
      limit_price: 500,
      estimated_notional: 1000,
      environment: "live",
      account_id: "U7654321",
    }),
    ...mock.orders,
  ];
  await panel.getByRole("button", { name: "Refresh", exact: true }).click();
  await expect(state).toContainText("Live (U)");
  const liveItem = pendingList(panel).getByRole("listitem").filter({ hasText: "SPY" });
  await expect(liveItem).toContainText("Account U7654321 · Live");
  await liveItem.getByRole("button", { name: "Approve & send" }).click();
  const confirm = liveItem.getByRole("button", { name: "Confirm live send" });
  await expect(confirm).toBeVisible();
  await expect(liveItem).toContainText("real-money order");
  const password = liveItem.getByLabel("Quantara password", { exact: true });
  await expect(password).toHaveAttribute("type", "password");
  await expect(password).toBeFocused();
  // Without the password nothing can be sent.
  await expect(confirm).toBeDisabled();
  await password.press("Enter");
  await page.waitForTimeout(300);
  expect(approved).toEqual(["paperorder1"]);
  // The confirmation step is readable on desktop and phone.
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: 860 });
    await page.waitForTimeout(150);
    const { bad } = await readability(liveItem);
    expect(bad, `live confirmation at ${width}px`).toEqual([]);
  }
  await page.setViewportSize({ width: 1280, height: 900 });
  // Back returns to the first step, still without sending, and forgets the password.
  await password.fill("typed then abandoned");
  await liveItem.getByRole("button", { name: "Back" }).click();
  await expect(confirm).toHaveCount(0);
  expect(approved).toEqual(["paperorder1"]);
  await liveItem.getByRole("button", { name: "Approve & send" }).click();
  await expect(password).toHaveValue("");
  await password.fill("owner-live-password");
  await expect(confirm).toBeEnabled();
  const liveRequest = page.waitForRequest(
    (r) =>
      r.method() === "POST" &&
      new URL(r.url()).pathname === "/api/broker/orders/liveorder2/approve",
  );
  await confirm.click();
  const liveBody = (await liveRequest).postDataJSON() as Record<string, unknown>;
  expect(liveBody).toEqual({
    expected_account_id: "U7654321",
    expected_environment: "live",
    confirm_warnings: false,
    password: "owner-live-password",
  });
  expect(approved).toEqual(["paperorder1", "liveorder2"]);
  await expect(
    recentList(panel).getByRole("listitem").filter({ hasText: "8002" }),
  ).toContainText("Submitted");
  await expect(panel.getByLabel("Quantara password", { exact: true })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("unknown orders are pinned first and IBKR warnings need an explicit confirmation", async ({
  page,
}) => {
  test.setTimeout(120000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const ibkrWarning =
    "The order size exceeds the precautionary size limit for XIU.TO. Are you sure you want to submit this order?";
  const unknownError =
    "The order may have reached IBKR but no reply was recorded (read timed out); it is marked unknown.";
  const mock = {
    orders: [
      pendingOrder("warnorder1"),
      pendingOrder("pendorder2", { symbol: "VFV.TO", limit_price: 120, estimated_notional: 1200 }),
      // Listed last by the server, but pinned first on screen.
      pendingOrder("lostorder3", {
        symbol: "SPY",
        currency: "USD",
        quantity: 2,
        limit_price: 500,
        estimated_notional: 1000,
        status: "unknown",
        last_error: unknownError,
      }),
    ] as Order[],
  };
  const approveBodies: Record<string, unknown>[] = [];
  const blocked: string[] = [];
  let syncs = 0;
  await page.route("**/api/broker/snapshot", (route: Route) =>
    route.fulfill({
      json: connectedSnapshot({
        environment: "paper",
        account: "DU7654321",
        liveEnabled: false,
        orders: mock.orders,
      }),
    }),
  );
  await page.route("**/api/broker/orders/*/approve", (route: Route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-2)!;
    const body = route.request().postDataJSON() as Record<string, unknown>;
    approveBodies.push(body);
    if (id === "lostorder3") blocked.push("approve");
    const found = mock.orders.find((o) => o.id === id)!;
    // First approval: IBKR asks to confirm a precautionary warning; nothing is sent.
    const next: Order =
      found.status === "pending_approval"
        ? { ...found, status: "awaiting_confirmation", warnings: [ibkrWarning] }
        : body.confirm_warnings === true
          ? {
              ...found,
              status: "submitted",
              broker_order_id: "9101",
              broker_status: "PreSubmitted",
            }
          : found;
    mock.orders = mock.orders.map((o) => (o.id === id ? next : o));
    return route.fulfill({ json: next });
  });
  await page.route("**/api/broker/orders/*/dismiss", (route: Route) => {
    blocked.push("dismiss");
    return route.fulfill({ status: 409, json: { detail: "refused" } });
  });
  await page.route("**/api/broker/sync", (route: Route) => {
    syncs += 1;
    return route.fulfill({
      json: {
        synced_at: new Date().toISOString(),
        updated_count: 0,
        orders: mock.orders,
        execution_summary: { fills_count: 0 },
      },
    });
  });

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/#bot");
  const panel = await openBroker(page);
  const cards = pendingList(panel).locator(":scope > li");
  await expect(cards).toHaveCount(3);

  // The unknown order: pinned first, its error and client order ID in words, and
  // only a way to check it at IBKR.
  const lost = cards.nth(0);
  await expect(lost).toContainText("2 SPY");
  await expect(lost.getByText("Unknown — check at IBKR", { exact: true })).toBeVisible();
  await expect(lost).toContainText(unknownError);
  await expect(lost).toContainText(mock.orders[2].c_oid);
  await expect(lost).toContainText("Account DU7654321 · Paper");
  await expect(lost.getByRole("button", { name: /Approve|Confirm/ })).toHaveCount(0);
  await expect(lost.getByRole("button", { name: "Dismiss" })).toHaveCount(0);
  const syncRequest = page.waitForRequest(
    (r) => r.method() === "POST" && new URL(r.url()).pathname === "/api/broker/sync",
  );
  await lost.getByRole("button", { name: "Check at IBKR" }).click();
  await syncRequest;
  expect(syncs).toBe(1);
  await expect(cards.nth(0)).toContainText("Unknown — check at IBKR");

  // First approval of XIU.TO: IBKR's warning comes back and nothing was sent.
  const warnItem = cards.filter({ hasText: "XIU.TO" });
  await warnItem.getByRole("button", { name: "Approve & send" }).click();
  await expect(warnItem).toContainText("Awaiting IBKR confirmation");
  await expect(warnItem.getByRole("list", { name: "IBKR warnings" })).toContainText(ibkrWarning);
  await expect(warnItem).toContainText("Nothing has been sent yet.");
  await expect(
    panel.getByRole("status").filter({ hasText: "IBKR asked to confirm 1 warning" }),
  ).toBeVisible();
  expect(approveBodies[0]).toEqual({
    expected_account_id: "DU7654321",
    expected_environment: "paper",
    confirm_warnings: false,
  });
  // Pinned below the unknown order and above the plain proposal.
  await expect(cards.nth(0)).toContainText("Unknown — check at IBKR");
  await expect(cards.nth(1)).toContainText("Awaiting IBKR confirmation");
  await expect(cards.nth(2)).toContainText("VFV.TO");
  await expect(cards.nth(2)).toContainText("Pending approval");
  await expect(warnItem.getByRole("button", { name: "Dismiss" })).toBeVisible();

  // The page holds the open panel to the soft-design rules with these states on it.
  const { bad } = await readability(panel);
  expect(bad, "unknown and awaiting-confirmation cards").toEqual([]);

  // Confirming the warnings sends confirm_warnings: true.
  const confirmRequest = page.waitForRequest(
    (r) =>
      r.method() === "POST" &&
      new URL(r.url()).pathname === "/api/broker/orders/warnorder1/approve",
  );
  await warnItem.getByRole("button", { name: "Confirm IBKR warnings & send" }).click();
  const confirmBody = (await confirmRequest).postDataJSON() as Record<string, unknown>;
  expect(confirmBody).toEqual({
    expected_account_id: "DU7654321",
    expected_environment: "paper",
    confirm_warnings: true,
  });
  await expect(
    recentList(panel).getByRole("listitem").filter({ hasText: "9101" }),
  ).toContainText("Submitted");
  await expect(cards).toHaveCount(2);
  expect(blocked).toEqual([]);
  expect(errors).toEqual([]);
});

/** Problems with visible text inside `scope`: contrast below AA or size below 13px. */
async function readability(scope: Locator) {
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
      if (el.closest(".sr-only, script, style, svg")) continue;
      const own = Array.from(el.childNodes).some(
        (n) => n.nodeType === 3 && (n.textContent ?? "").trim().length > 0,
      );
      const rect = el.getBoundingClientRect();
      if (!own || rect.width === 0 || rect.height === 0) continue;
      const style = getComputedStyle(el);
      const size = parseFloat(style.fontSize);
      const label = `${el.tagName.toLowerCase()}.${String(el.className).split(" ")[0]} "${(el.textContent ?? "").trim().slice(0, 30)}"`;
      if (size < 13) bad.push("small " + size + "px " + label);
      if (el.closest("[disabled], [aria-disabled='true']")) continue;
      let opacity = 1;
      for (let n: Element | null = el; n; n = n.parentElement)
        opacity *= parseFloat(getComputedStyle(n).opacity);
      const color = parse(style.color);
      const back = behind(el);
      const fore = over([color[0], color[1], color[2], color[3] * opacity], back);
      const ratio =
        (Math.max(lum(fore), lum(back)) + 0.05) / (Math.min(lum(fore), lum(back)) + 0.05);
      const bold = parseInt(style.fontWeight, 10) >= 700;
      const need = size >= 24 || (size >= 18.66 && bold) ? 3 : 4.5;
      checked += 1;
      if (ratio < need) bad.push("contrast " + ratio.toFixed(2) + " " + label);
    }
    // Rules between parts break the soft look (form controls keep their outlines).
    for (const el of Array.from(root.querySelectorAll("*"))) {
      const box = el.getBoundingClientRect();
      if (box.width < 160 || box.height === 0) continue;
      if (el.closest("input, select, textarea, button, summary, svg, .sr-only")) continue;
      const style = getComputedStyle(el);
      for (const side of ["Top", "Bottom"] as const) {
        const w = parseFloat(style[("border" + side + "Width") as "borderTopWidth"]);
        const kind = style[("border" + side + "Style") as "borderTopStyle"];
        const colour = parse(style[("border" + side + "Color") as "borderTopColor"]);
        if (w > 0 && kind !== "none" && colour[3] > 0.02)
          bad.push("rule " + el.tagName + "." + el.className + " " + side);
      }
    }
    if (document.documentElement.scrollWidth > window.innerWidth)
      bad.push(
        "horizontal overflow " + document.documentElement.scrollWidth + " > " + window.innerWidth,
      );
    return { bad, checked };
  });
}

test("the open broker panel is readable with AA contrast, light and dark, desktop and phone", async ({
  page,
}) => {
  test.setTimeout(120000);
  // A full panel: kill switch on, live locked, a pending order with safety
  // warnings and a last error, a submitted and a dismissed order, balances
  // and positions.
  await page.route("**/api/broker/snapshot", (route: Route) =>
    route.fulfill({
      json: connectedSnapshot({
        environment: "paper",
        account: "DU7654321",
        liveEnabled: false,
        killSwitch: true,
        sweepVerified: false,
        orders: [
          pendingOrder("contrast5", {
            symbol: "VFV.TO",
            status: "unknown",
            last_error:
              "The order may have reached IBKR but no reply was recorded; it is marked unknown.",
          }),
          pendingOrder("contrast6", {
            symbol: "XEQT.TO",
            status: "awaiting_confirmation",
            warnings: [
              "The order size exceeds the precautionary size limit. Are you sure you want to submit this order?",
            ],
          }),
          pendingOrder("contrast7", {
            symbol: "ZSP.TO",
            status: "partially_filled",
            broker_order_id: "7007",
            broker_status: "Submitted",
            filled_qty: 4,
            avg_fill_price: 35.05,
          }),
          pendingOrder("contrast8", {
            symbol: "XBB.TO",
            status: "cancelling",
            broker_order_id: "7008",
            broker_status: "PendingCancel",
          }),
          pendingOrder("contrast9", {
            symbol: "XIC.TO",
            status: "rejected",
            last_error: "IBKR refused the order: outside regular trading hours.",
          }),
          pendingOrder("contrast1", {
            note: "Rebalance toward the TSX core",
            preflight_warnings: [
              "Broker kill switch is active: new buys are blocked; sells remain allowed.",
            ],
            last_error:
              "IBKR gateway returned HTTP 500: an unusually long gateway message that must wrap on a phone",
          }),
          pendingOrder("contrast2", {
            symbol: "SPY",
            side: "SELL",
            order_type: "MKT",
            limit_price: null,
            estimated_price: 510.25,
            currency: "USD",
            quantity: 3,
            estimated_notional: 1530.75,
          }),
          pendingOrder("contrast3", {
            status: "submitted",
            broker_order_id: "7001",
            broker_status: "PreSubmitted",
          }),
          pendingOrder("contrast4", { status: "dismissed", symbol: "ZAG.TO" }),
        ],
      }),
    }),
  );
  for (const theme of ["light", "dark"] as const) {
    await page.addInitScript((t) => localStorage.setItem("quantara-theme", t), theme);
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 860 });
      await page.goto("about:blank");
      await page.goto("/#bot");
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      const panel = await openBroker(page);
      await expect(panel.getByRole("list", { name: "Broker state" })).toContainText(
        "Gateway connected",
      );
      await expect(panel.getByRole("list", { name: "Broker state" })).toContainText(
        "Broker kill switch on",
      );
      await expect(
        panel.getByRole("alert").filter({
          hasText: "open IBKR orders could not be verified — check IBKR directly.",
        }),
      ).toBeVisible();
      await expect(
        pendingList(panel).locator(":scope > li").first(),
      ).toContainText("Unknown — check at IBKR");
      await expect(panel.getByRole("list", { name: "IBKR warnings" })).toBeVisible();
      await expect(
        recentList(panel).getByRole("listitem").filter({ hasText: "7008" }),
      ).toContainText("Cancelling");
      await expect(panel.getByRole("region", { name: "IBKR positions" })).toBeVisible();
      // Measure settled colours, not a control halfway through its transition.
      await panel.evaluate((el) =>
        Promise.all(
          el
            .getAnimations({ subtree: true })
            .filter((a) => a.effect?.getTiming().iterations !== Infinity)
            .map((a) => a.finished.catch(() => undefined)),
        ),
      );
      await page.waitForTimeout(250);
      const { bad, checked } = await readability(panel);
      expect(checked, `${theme} at ${width}px has text to check`).toBeGreaterThan(40);
      expect(bad, `${theme} at ${width}px`).toEqual([]);
    }
  }
});

test("the broker panel shows the not-signed-in state and refresh button when the gateway needs login", async ({
  page,
}) => {
  await page.route("**/api/broker/snapshot", (route: Route) => {
    const snap = connectedSnapshot({
      environment: "paper",
      account: "DU7654321",
      liveEnabled: false,
      killSwitch: false,
      orders: [],
    });
    return route.fulfill({
      json: {
        ...snap,
        gateway: {
          reachable: true,
          authenticated: false,
          connected: false,
          url: "https://127.0.0.1:5000/v1/api",
          error: null,
        },
        balances: {},
        positions: [],
        open_orders: [],
      },
    });
  });

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/#bot");
  const panel = await openBroker(page);
  await expect(panel.getByRole("list", { name: "Broker state" })).toContainText(
    "Gateway not signed in",
  );
  await expect(
    panel.getByText("Sign in to the gateway at https://127.0.0.1:5000 in your browser, then refresh."),
  ).toBeVisible();
  await expect(panel.getByRole("button", { name: "Refresh" })).toBeVisible();
});

const planRegion = (panel: Locator) => panel.getByRole("region", { name: "Rebalance plan" });

test("an offline dry-run rebalance plan cannot be staged and never contacts IBKR", async ({
  page,
}) => {
  test.setTimeout(120000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  // Anything that would reach IBKR: approval, cancellation or an execution sync.
  const sends: string[] = [];
  // Any attempt to stage the dry-run plan.
  const stages: string[] = [];
  page.on("request", (r) => {
    const path = new URL(r.url()).pathname;
    if (/\/api\/broker\/(orders\/[^/]+\/(approve|cancel)|sync)$/.test(path)) sends.push(path);
    if (path === "/api/broker/rebalance-plan/stage") stages.push(path);
  });

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/#bot");
  const panel = await openBroker(page);
  await expect(panel.getByRole("list", { name: "Broker state" })).toContainText("Gateway offline");
  const plan = planRegion(panel);
  await plan
    .getByRole("combobox", { name: "Target source", exact: true })
    .selectOption({ label: "Custom weights" });
  await plan.getByLabel("Target weights", { exact: true }).fill("XIU.TO=0.6, SPY=0.4");
  await plan.getByLabel("Prices", { exact: true }).fill("XIU.TO=35, SPY=500");
  await expect(plan.getByLabel("Deadband (bps)", { exact: true })).toHaveValue("100");
  await plan.getByLabel("Dry-run equity", { exact: true }).fill("10000");
  const built = page.waitForResponse(
    (r) =>
      r.request().method() === "POST" &&
      new URL(r.url()).pathname === "/api/broker/rebalance-plan",
  );
  await plan.getByRole("button", { name: "Build rebalance plan" }).click();
  const planResponse = await built;
  expect(planResponse.ok()).toBeTruthy();
  const sentPlan = planResponse.request().postDataJSON() as Record<string, unknown>;
  expect(sentPlan.target_weights).toEqual({ "XIU.TO": 0.6, SPY: 0.4 });
  expect(sentPlan.prices).toEqual({ "XIU.TO": 35, SPY: 500 });
  expect(sentPlan.cash_override).toBe(10000);
  expect(sentPlan.deadband_bps).toBe(100);
  const body = (await planResponse.json()) as { dry_run: boolean; legs: unknown[] };
  expect(body.dry_run).toBe(true);
  expect(body.legs).toHaveLength(2);

  await expect(
    plan.getByText("Offline dry-run: live IBKR holdings were not read.", { exact: true }),
  ).toBeVisible();
  const legs = plan.getByRole("list", { name: "Planned legs" }).locator(":scope > li");
  await expect(legs).toHaveCount(2);
  for (const symbol of ["XIU.TO", "SPY"]) {
    const leg = legs.filter({ hasText: symbol });
    await expect(leg).toContainText("BUY");
    await expect(leg).toContainText(/Almgren impact \d+\.\d\d bps/);
    await expect(leg).toContainText("Notional");
  }
  await expect(plan).toContainText("0 sells, 2 buys");
  await expect(plan).toContainText("10,000.00 CAD");
  await expect(plan).toContainText("Predicted Almgren impact ($)");

  // A dry-run plan never read IBKR holdings, so it cannot be staged: the button is
  // disabled, the reason is in words, and no staging request is ever sent.
  const stageButton = plan.getByRole("button", { name: "Stage plan for approval" });
  await expect(stageButton).toBeDisabled();
  await expect(
    plan.getByText("Dry-run plans cannot be staged; connect IBKR Gateway to stage orders.", {
      exact: true,
    }),
  ).toBeVisible();
  await expect(stageButton).toHaveAttribute("aria-describedby", "broker-plan-dry-run");
  await stageButton.click({ force: true });
  await page.waitForTimeout(400);
  expect(stages).toEqual([]);
  expect(sends).toEqual([]);
  expect(errors).toEqual([]);
});

/** A plan from a connected gateway: a superficial-loss SELL before a blocked BUY. */
const connectedPlan = {
  as_of: "2026-12-08T15:00:00+00:00",
  total_equity: 31234.56,
  currency: "CAD",
  deadband_bps: 100,
  legs: [
    {
      symbol: "XIU.TO",
      target_weight: 0.146,
      current_weight: 0.199587,
      delta_weight: -0.053587,
      side: "SELL",
      quantity: 50,
      order_type: "LMT",
      limit_price: 33.5,
      estimated_price: 33.5,
      reference_price: 33.5,
      currency: "CAD",
      current_qty: 150,
      notional: 1675,
      predicted_impact_bps: 0.12,
      predicted_impact_dollars: 0.02,
      avg_cost: 35.1,
      last_buy_date: "2026-11-30",
      superficial_loss_risk: true,
      tax_warning:
        "CRA 30-day superficial-loss warning: selling at a loss within 30 days of a buy on 2026-11-30 may deny the capital loss.",
      note: "Rebalance XIU.TO from 19.96% to 14.60%",
      preflight_warnings: [],
    },
    {
      symbol: "SPY",
      target_weight: 0.05,
      current_weight: 0,
      delta_weight: 0.05,
      side: "BUY",
      quantity: 3,
      order_type: "LMT",
      limit_price: 510.25,
      estimated_price: 510.25,
      reference_price: 510.25,
      currency: "USD",
      current_qty: 0,
      notional: 1530.75,
      predicted_impact_bps: 0.05,
      predicted_impact_dollars: 0.01,
      avg_cost: null,
      last_buy_date: null,
      superficial_loss_risk: false,
      tax_warning: null,
      note: "Rebalance SPY from 0.00% to 5.00%",
      preflight_warnings: ["Daily buy notional 11530.75 would exceed the 10000.00 cap."],
    },
  ],
  skipped_deadband: [{ symbol: "ZAG.TO" }],
  skipped_no_price: [],
  skipped_too_small: [],
  fx_note:
    "Some legs trade in a currency other than CAD; prices and equity were used as given, without currency conversion.",
  note: "Research plan only: nothing was sent to IBKR. Every staged leg still needs your approval. Impact figures are Almgren et al. (2005) estimates; tax warnings are informational, not tax advice.",
  summary: {
    leg_count: 2,
    buy_count: 1,
    sell_count: 1,
    total_turnover_dollars: 3205.75,
    total_predicted_impact_dollars: 0.03,
    superficial_loss_warnings: 1,
    blocked_legs: 1,
  },
  dry_run: false,
  dry_run_warning: null,
  gateway_error: null,
  target_source: "manual",
  paper_account_id: null,
  account_id: "DU7654321",
  environment: "paper",
};

test("the CRA superficial-loss shield, execution sync and slippage drift alert are readable", async ({
  page,
}) => {
  test.setTimeout(150000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const working = pendingOrder("syncorder1", {
    status: "submitted",
    order_type: "LMT",
    limit_price: 35.2,
    estimated_price: 35,
    quantity: 150,
    estimated_notional: 5280,
    broker_order_id: "9001",
    broker_status: "Submitted",
  });
  const filled = {
    ...working,
    status: "filled",
    broker_status: "Filled",
    filled_qty: 150,
    avg_fill_price: 35.1225,
    commission: 1.5,
    arrival_price: 35,
    shortfall_bps: 35.0,
    shortfall_dollars: 52.5,
    predicted_impact_bps: 4.0,
  };
  let syncs = 0;
  await page.route("**/api/broker/snapshot", (route: Route) =>
    route.fulfill({
      json: connectedSnapshot({
        environment: "paper",
        account: "DU7654321",
        liveEnabled: false,
        orders: [working],
      }),
    }),
  );
  await page.route("**/api/broker/rebalance-plan", (route: Route) =>
    route.fulfill({ json: connectedPlan }),
  );
  await page.route("**/api/broker/sync", (route: Route) => {
    syncs += 1;
    return route.fulfill({
      json: {
        synced_at: "2026-12-08T15:05:00+00:00",
        updated_count: 1,
        orders: [filled],
        execution_summary: {
          fills_count: 1,
          avg_shortfall_bps: 35.0,
          total_shortfall_dollars: 52.5,
          total_commission: 1.5,
          avg_predicted_impact_bps: 4.0,
          slippage_drift_alert: true,
          alert_threshold_bps: 15.0,
        },
      },
    });
  });

  for (const theme of ["light", "dark"] as const) {
    // about:blank has no storage; the theme only matters on the app's own origin.
    await page.addInitScript((t) => {
      try {
        localStorage.setItem("quantara-theme", t);
      } catch {}
    }, theme);
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 860 });
      await page.goto("about:blank");
      await page.goto("/#bot");
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      const panel = await openBroker(page);
      await expect(panel.getByRole("list", { name: "Broker state" })).toContainText(
        "Gateway connected",
      );

      // The plan: SELL before BUY, the superficial-loss pill and its warning in words.
      const plan = planRegion(panel);
      await plan
        .getByRole("combobox", { name: "Target source", exact: true })
        .selectOption({ label: "Custom weights" });
      await plan.getByLabel("Target weights", { exact: true }).fill("XIU.TO=0.146, SPY=0.05");
      await plan.getByRole("button", { name: "Build rebalance plan" }).click();
      const legs = plan.getByRole("list", { name: "Planned legs" }).locator(":scope > li");
      await expect(legs).toHaveCount(2);
      await expect(legs.nth(0)).toContainText("SELL");
      await expect(legs.nth(0)).toContainText("50 XIU.TO");
      await expect(legs.nth(1)).toContainText("BUY");
      await expect(legs.nth(1)).toContainText("3 SPY");
      await expect(legs.nth(0).getByText("Superficial loss", { exact: true })).toBeVisible();
      await expect(legs.nth(0)).toContainText(
        "CRA 30-day superficial-loss warning: selling at a loss within 30 days of a buy on 2026-11-30 may deny the capital loss.",
      );
      await expect(legs.nth(1).getByText("Superficial loss", { exact: true })).toHaveCount(0);
      await expect(
        plan.getByRole("alert").filter({
          hasText: "CRA 30-day superficial-loss warning on 1 sell leg",
        }),
      ).toBeVisible();
      await expect(
        plan.getByRole("alert").filter({
          hasText: "Checks prior 30-day buys only; CRA rules also cover 30 days after a sale.",
        }),
      ).toBeVisible();
      await expect(legs.nth(1).getByRole("list", { name: "Safety checks" })).toContainText(
        "would exceed",
      );
      await expect(plan).toContainText("1 sell, 1 buy");
      await expect(plan).not.toContainText("Offline dry-run");
      await expect(plan.getByRole("button", { name: "Stage plan for approval" })).toBeEnabled();

      // Sync executions: the drift alert, the shortfall strip and the filled order.
      const before = syncs;
      await panel.getByRole("button", { name: "Sync executions", exact: true }).click();
      const quality = panel.getByRole("region", { name: "Execution quality" });
      await expect(quality).toBeVisible();
      expect(syncs).toBe(before + 1);
      await expect(quality.getByText("Slippage drift alert", { exact: true })).toBeVisible();
      await expect(quality.getByRole("alert")).toContainText(
        "Live execution shortfall exceeded 2× the Almgren prediction.",
      );
      await expect(quality).toContainText("+35.0 bps");
      await expect(quality).toContainText("$52.50");
      await expect(quality).toContainText("$1.50");
      await expect(quality).toContainText("4.00 bps");
      await expect(
        panel.getByRole("status").filter({ hasText: "1 order was updated from IBKR." }),
      ).toBeVisible();
      const done = recentList(panel).getByRole("listitem").filter({ hasText: "9001" });
      await expect(done).toContainText("Filled");
      await expect(done).toContainText("Filled 150 of 150 at avg 35.12 CAD");
      await expect(done).toContainText("Shortfall +35.0 bps (52.50 CAD)");
      await expect(done.getByRole("button", { name: "Cancel order" })).toHaveCount(0);

      await panel.evaluate((el) =>
        Promise.all(
          el
            .getAnimations({ subtree: true })
            .filter((a) => a.effect?.getTiming().iterations !== Infinity)
            .map((a) => a.finished.catch(() => undefined)),
        ),
      );
      await page.waitForTimeout(250);
      const { bad, checked } = await readability(panel);
      expect(checked, `${theme} at ${width}px has text to check`).toBeGreaterThan(40);
      expect(bad, `${theme} at ${width}px`).toEqual([]);
    }
  }

  // Staging a connected (not dry-run) plan posts only the nine BrokerStageLeg
  // fields per leg, says it is not a dry run, and contacts no one but the API.
  const stagedOrders = connectedPlan.legs.map((leg, index) =>
    pendingOrder("staged" + index, {
      symbol: leg.symbol,
      side: leg.side as "BUY" | "SELL",
      quantity: leg.quantity,
      limit_price: leg.limit_price,
      currency: leg.currency,
      estimated_notional: leg.notional,
      note: leg.note,
    }),
  );
  await page.route("**/api/broker/rebalance-plan/stage", (route: Route) =>
    route.fulfill({ json: { staged_count: stagedOrders.length, orders: stagedOrders } }),
  );
  await page.route("**/api/broker/orders", (route: Route) =>
    route.fulfill({ json: [...stagedOrders, filled] }),
  );
  const panel = page.getByRole("region", { name: "IBKR Canada broker" });
  const plan = planRegion(panel);
  await plan.getByRole("button", { name: "Build rebalance plan" }).click();
  const stageButton = plan.getByRole("button", { name: "Stage plan for approval" });
  await expect(stageButton).toBeEnabled();
  await expect(
    plan.getByText("Dry-run plans cannot be staged; connect IBKR Gateway to stage orders."),
  ).toHaveCount(0);
  const stageRequest = page.waitForRequest(
    (r) =>
      r.method() === "POST" &&
      new URL(r.url()).pathname === "/api/broker/rebalance-plan/stage",
  );
  await stageButton.click();
  const stageBody = (await stageRequest).postDataJSON() as {
    legs: Record<string, unknown>[];
    source_paper_id: string | null;
    dry_run: boolean;
  };
  expect(stageBody.source_paper_id).toBeNull();
  expect(stageBody.dry_run).toBe(false);
  expect(stageBody.legs).toHaveLength(2);
  for (const leg of stageBody.legs)
    expect(Object.keys(leg).sort()).toEqual(
      [
        "currency",
        "estimated_price",
        "limit_price",
        "note",
        "order_type",
        "predicted_impact_bps",
        "quantity",
        "side",
        "symbol",
      ].sort(),
    );
  expect(stageBody.legs[0]).toMatchObject({
    symbol: "XIU.TO",
    side: "SELL",
    quantity: 50,
    order_type: "LMT",
    limit_price: 33.5,
    currency: "CAD",
    predicted_impact_bps: 0.12,
  });
  expect(stageBody.legs[1]).toMatchObject({ symbol: "SPY", side: "BUY", currency: "USD" });
  await expect(
    plan
      .getByRole("status")
      .filter({ hasText: "Staged 2 orders for approval. Nothing has been sent to IBKR." }),
  ).toBeVisible();
  for (const order of stagedOrders) {
    const item = pendingList(panel).getByRole("listitem").filter({ hasText: order.c_oid });
    await expect(item).toHaveCount(1);
    await expect(item).toContainText("Pending approval");
  }
  expect(errors).toEqual([]);
});
