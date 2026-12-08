import { test, expect } from "./fixtures";
import type { Locator, Page, Route } from "@playwright/test";

/**
 * The IBKR Canada broker panel at the foot of `#bot`. The first test runs
 * against the real API with no gateway listening (the e2e API points at the
 * default https://127.0.0.1:5000, where nothing runs), so the offline path,
 * caps, proposals, the kill switch and dismissal are all real. The second
 * mocks a signed-in gateway to exercise approval, the live two-step
 * confirmation and cancellation without touching IBKR. The third holds the
 * open panel to the soft-design rules.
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
  const saved = (
    (await (await page.request.get("/api/broker/orders")).json()) as Order[]
  ).find((o) => o.id === order.id)!;
  expect(saved.status).toBe("pending_approval");
  expect(saved.broker_order_id).toBeNull();
  expect(saved.submitted_at ?? null).toBeNull();
  expect(approvals).toEqual([]);

  // The broker kill switch: on, then released.
  await again.getByRole("button", { name: "Broker kill switch", exact: true }).click();
  const brokerState = again.getByRole("list", { name: "Broker state" });
  await expect(brokerState).toContainText("Broker kill switch on");
  await expect(
    again.getByText("New buys are blocked; sells remain allowed.", { exact: false }),
  ).toBeVisible();
  await expect(again.getByRole("status").filter({ hasText: "Broker kill switch engaged." })).toBeVisible();
  await again.getByRole("button", { name: "Release kill switch", exact: true }).click();
  await expect(brokerState).not.toContainText("Broker kill switch on");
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
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const mock = {
    environment: "paper" as "paper" | "live",
    account: "DU7654321",
    orders: [pendingOrder("paperorder1")],
  };
  const approved: string[] = [];
  const cancelled: string[] = [];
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
  await page.route("**/api/broker/orders/*/cancel", (route: Route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-2)!;
    cancelled.push(id);
    const found = mock.orders.find((o) => o.id === id)!;
    const done = { ...found, status: "cancelled" };
    mock.orders = mock.orders.map((o) => (o.id === id ? done : o));
    return route.fulfill({ json: done });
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

  // Paper: Approve & send transmits immediately.
  const paperItem = pendingList(panel).getByRole("listitem").filter({ hasText: "XIU.TO" });
  const approveRequest = page.waitForRequest(
    (r) =>
      r.method() === "POST" &&
      new URL(r.url()).pathname === "/api/broker/orders/paperorder1/approve",
  );
  await paperItem.getByRole("button", { name: "Approve & send" }).click();
  await approveRequest;
  expect(approved).toEqual(["paperorder1"]);
  await expect(panel.getByRole("button", { name: "Confirm live send" })).toHaveCount(0);
  await expect(panel.getByText("No orders are waiting for approval.")).toBeVisible();
  const sentItem = recentList(panel).getByRole("listitem").filter({ hasText: "7001" });
  await expect(sentItem).toContainText("Submitted");
  await expect(sentItem).toContainText("Broker order 7001");

  // Cancel the submitted order at IBKR.
  const cancelRequest = page.waitForRequest(
    (r) =>
      r.method() === "POST" &&
      new URL(r.url()).pathname === "/api/broker/orders/paperorder1/cancel",
  );
  await sentItem.getByRole("button", { name: "Cancel order" }).click();
  await cancelRequest;
  expect(cancelled).toEqual(["paperorder1"]);
  await expect(sentItem).toContainText("Cancelled");
  await expect(sentItem.getByRole("button", { name: "Cancel order" })).toHaveCount(0);

  // Live: the first click only asks; the second sends.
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
  await liveItem.getByRole("button", { name: "Approve & send" }).click();
  const confirm = liveItem.getByRole("button", { name: "Confirm live send" });
  await expect(confirm).toBeVisible();
  await expect(liveItem).toContainText("real-money order");
  await expect(liveItem.getByRole("button", { name: "Back" })).toBeFocused();
  await page.waitForTimeout(300);
  expect(approved).toEqual(["paperorder1"]);
  // Back returns to the first step, still without sending.
  await liveItem.getByRole("button", { name: "Back" }).click();
  await expect(confirm).toHaveCount(0);
  expect(approved).toEqual(["paperorder1"]);
  await liveItem.getByRole("button", { name: "Approve & send" }).click();
  const liveRequest = page.waitForRequest(
    (r) =>
      r.method() === "POST" &&
      new URL(r.url()).pathname === "/api/broker/orders/liveorder2/approve",
  );
  await liveItem.getByRole("button", { name: "Confirm live send" }).click();
  await liveRequest;
  expect(approved).toEqual(["paperorder1", "liveorder2"]);
  await expect(
    recentList(panel).getByRole("listitem").filter({ hasText: "8002" }),
  ).toContainText("Submitted");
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
        orders: [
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
