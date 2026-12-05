import { tools } from "../lib/research-tools";
import {
  expect,
  test,
  openAction,
  openWorkspace,
  signIn,
  goTo,
} from "./fixtures";
import type { Portfolio } from "../lib/client";

const portfolios: Portfolio[] = [
  {
    id: "current-usd",
    name: "Core portfolio",
    currency: "USD",
    balance: {
      cash: 63500,
      currency: "USD",
      holdings: { AAPL: 100.125, MSFT: 50 },
      accounts: {},
    },
    transactions: [
      {
        external_id: "usd-buy",
        timestamp: "2024-01-03T14:30:00Z",
        type: "buy",
        symbol: "AAPL",
        quantity: 100.125,
        price: 180,
        amount: 0,
        fee: 0,
        currency: "USD",
        account: "main",
        account_type: "taxable",
        affiliated: false,
      },
    ],
  },
  {
    id: "current-cad",
    name: "Canadian portfolio",
    currency: "CAD",
    balance: {
      cash: 18250.37,
      currency: "CAD",
      holdings: { RY: 12.75 },
      accounts: {},
    },
    transactions: [
      {
        external_id: "cad-buy",
        timestamp: "2024-01-04T14:30:00Z",
        type: "buy",
        symbol: "RY",
        quantity: 12.75,
        price: 130,
        amount: 0,
        fee: 0,
        currency: "CAD",
        account: "main",
        account_type: "taxable",
        affiliated: false,
      },
    ],
  },
];

test("Current uses the active portfolio currency and fractional holdings", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  let selection = {};
  await page.route("**/api/companion/context", async (route) => {
    if (route.request().method() === "PUT")
      selection = { ...selection, ...route.request().postDataJSON() };
    await route.fulfill({ json: selection });
  });
  await page.route("**/api/portfolios", (route) =>
    route.fulfill({ json: portfolios }),
  );
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { theme: "light", watchlist: ["NVDA", "GOOGL"] } }),
  );
  await page.route("**/api/backtests", (route) =>
    route.fulfill({
      json: [
        {
          id: "current-study",
          name: "Recorded fixture study",
          engine_version: 2,
          state: {
            equity: [
              { timestamp: "2024-01-01T14:30:00Z", equity: 100000 },
              { timestamp: "2024-02-01T14:30:00Z", equity: 101000 },
              { timestamp: "2024-03-01T14:30:00Z", equity: 98000 },
              { timestamp: "2024-04-01T14:30:00Z", equity: 102000 },
            ],
          },
          metrics: { total_return: 0.02, max_drawdown: 0.0297, sharpe: 0.4 },
        },
      ],
    }),
  );
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/#portfolio");
  const hero = page.getByRole("region", { name: "Core portfolio" });
  await expect(hero.getByRole("heading", { level: 1 })).toHaveText(
    "Core portfolio",
  );
  // The soft look carries no texture behind the heading.
  expect(
    await hero.evaluate(
      (el) => getComputedStyle(el, "::before").backgroundImage,
    ),
  ).toBe("none");
  // One navigation landmark with five entries replaces the two rows of tabs.
  const nav = page.getByRole("navigation", { name: "Workspace", exact: true });
  await expect(nav.getByRole("link")).toHaveCount(5);
  await expect(nav.getByRole("link", { name: "Portfolio" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  await expect(
    page.getByRole("img", { name: "Simulated equity", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("table", { name: "Recorded holdings for Core portfolio" }),
  ).toContainText("100.125");
  await expect(hero).toContainText("63,500");
  await page.screenshot({
    path: "../runtime/current-restored-desktop.png",
    fullPage: true,
  });

  await page.getByLabel("Active portfolio").selectOption("current-cad");
  await expect(page.locator(".current-hero")).toContainText("18,250.37");
  await page.getByLabel("Active portfolio").selectOption("current-usd");
  await expect(hero).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBeTruthy();
  await page.screenshot({
    path: "../runtime/current-restored-mobile.png",
    fullPage: true,
  });
  await page
    .getByRole("heading", { name: "Your watchlist", exact: true })
    .scrollIntoViewIfNeeded();
  await expect(
    page.getByRole("heading", { name: "Your watchlist" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Manage watchlist" }).click();
  await expect(page.getByLabel("Watchlist symbols")).toHaveValue(/NVDA/);
  await page.setViewportSize({ width: 1280, height: 900 });
  // The ask bar is on every screen, and a draft survives moving between them.
  const draft = page.getByRole("textbox", { name: "Message Quantara" });
  await draft.fill("Compare my holdings.");
  await page.goBack();
  await expect(hero).toBeVisible();
  await expect(draft).toHaveValue("Compare my holdings.");
  await goTo(page, "Today");
  await expect(
    page.getByRole("region", { name: "Conversation" }),
  ).toBeVisible();
  await goTo(page, "Portfolio");
  await expect(hero).toBeVisible();
  await expect(draft).toHaveValue("Compare my holdings.");
  await page.goForward();
  await expect(draft).toHaveValue("Compare my holdings.");
  await openAction(page, "View holdings");
  await expect(page.getByLabel("Active portfolio")).toHaveValue("current-usd");
  await expect(page.locator(".current-cash")).toContainText("63,500");
  await expect(page.locator(".current-cash")).toContainText("USD");
  await expect(page.locator(".current-cash")).toContainText(
    "Excludes holdings value",
  );
  const holdings = page.getByRole("table", {
    name: "Recorded holdings for Core portfolio",
  });
  await expect(
    holdings.getByRole("row").filter({ hasText: "AAPL" }),
  ).toContainText("100.125");
  await holdings.getByRole("button", { name: "Shares", exact: true }).click();
  await expect(
    holdings.getByRole("columnheader", { name: "Shares", exact: true }),
  ).toHaveAttribute("aria-sort", "ascending");
  await expect(holdings.locator("tbody tr").first()).toContainText("MSFT");
  await holdings.getByRole("button", { name: "Shares", exact: true }).click();
  await expect(holdings.locator("tbody tr").first()).toContainText("AAPL");
  await holdings.getByRole("button", { name: "Asset", exact: true }).click();
  await page
    .getByRole("combobox", { name: "Active portfolio", exact: true })
    .selectOption("current-cad");
  await expect(page.getByLabel("Active portfolio")).toHaveValue("current-cad");
  await expect(page.locator(".current-cash")).toContainText("18,250.37");
  await expect(page.locator(".current-cash")).toContainText("CAD");
  await expect(
    page.getByRole("table", {
      name: "Recorded holdings for Canadian portfolio",
    }),
  ).toContainText("12.75");
  await expect(page.locator(".holdings-table")).not.toContainText("AAPL");
  await page.getByRole("button", { name: "Manage transactions" }).click();
  await expect(page.getByRole("table")).toContainText("RY");
  await openAction(page, "Edit watchlist");
  await expect(page.getByLabel("Watchlist symbols")).toHaveValue(/NVDA/);
  await page.setViewportSize({ width: 375, height: 812 });
  await openAction(page, "View holdings");
  await expect(page.getByLabel("Active portfolio")).toHaveValue("current-cad");
  await expect(holdings).toHaveCount(0);
  await expect(
    page.getByRole("table", {
      name: "Recorded holdings for Canadian portfolio",
    }),
  ).toBeInViewport();
  await openAction(page, "Review backtests");
  const chart = page.getByRole("img", {
    name: "Portfolio equity",
    exact: true,
  });
  await expect(chart).toBeVisible();
  for (const width of [375, 1280]) {
    await page.setViewportSize({ width, height: 812 });
    const size = await chart.evaluate((el) => {
      const svg = el as unknown as SVGSVGElement;
      return (
        (parseFloat(getComputedStyle(svg.querySelector("text")!).fontSize) *
          svg.getBoundingClientRect().width) /
        svg.viewBox.baseVal.width
      );
    });
    expect(size).toBeGreaterThanOrEqual(10.5);
    await page
      .getByRole("slider", { name: "Inspect data point" })
      .press("Home");
    await expect(page.locator(".research-chart .metric-strip")).toContainText(
      "100,000",
    );
  }
  expect(errors).toEqual([]);
});

test("Current empty state offers a working portfolio creation path", async ({
  page,
}) => {
  await page.route("**/api/portfolios", (route) => route.fulfill({ json: [] }));
  await openWorkspace(page);
  await openAction(page, "View holdings");
  await expect(
    page.getByText("Create a portfolio to start recording cash and holdings."),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "Create portfolio", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Create a portfolio", exact: true }),
  ).toBeVisible();
});

test("all research tools remain reachable on desktop and mobile", async ({
  page,
}) => {
  test.setTimeout(150000);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await openWorkspace(page);
  const sections = tools
    .filter((tool) => tool.id !== "catch-up")
    .map((tool) => tool.name);
  for (const width of [1440, 375]) {
    await page.setViewportSize({ width, height: width === 1440 ? 1000 : 812 });
    for (const section of sections) {
      await openAction(page, section);
      await expect(
        page.getByRole("region", { name: section, exact: true }),
      ).toBeVisible();
      await expect
        .poll(() =>
          page.evaluate(
            () => document.documentElement.scrollWidth <= window.innerWidth,
          ),
        )
        .toBeTruthy();
      if (section === "Run a backtest" || section === "View holdings")
        await page.screenshot({
          path:
            "../runtime/current-" +
            section.toLowerCase().replaceAll(" ", "-") +
            "-" +
            width +
            "-screen.png",
          fullPage: true,
        });
    }
  }
  expect(errors).toEqual([]);
});

test("successful sign out returns to login without refreshing protected data", async ({
  page,
}) => {
  await signIn(page);
  await page.getByLabel("Account menu", { exact: true }).click();
  let postLogoutRefreshes = 0;
  page.on("request", (request) => {
    if (request.url().endsWith("/api/portfolios")) postLogoutRefreshes++;
  });
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(page.getByLabel("Password", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Welcome back." }),
  ).toBeVisible();
  await expect(page.locator(".login-art")).toBeVisible();
  await expect(page.locator("main").getByRole("alert")).toHaveCount(0);
  expect(postLogoutRefreshes).toBe(0);
});

test("failed sign out keeps the workspace available and reports the failure", async ({
  page,
}) => {
  await openWorkspace(page);
  await page.route("**/api/auth/logout", (route) =>
    route.fulfill({
      status: 503,
      json: { detail: "Sign out temporarily unavailable" },
    }),
  );
  await page.getByLabel("Account menu", { exact: true }).click();
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(page.locator("main").getByRole("alert")).toContainText(
    "Sign out temporarily unavailable",
  );
  await expect(page.getByLabel("Message Quantara")).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Sign out", exact: true }),
  ).toBeEnabled();
});

for (const failure of ["network", "server"] as const) {
  test(`appearance stays usable after a ${failure} save failure`, async ({
    page,
  }) => {
    let unavailable = true;
    let settings = { theme: "light", watchlist: ["NVDA"] };
    await page.route("**/api/settings", async (route) => {
      if (route.request().method() === "PUT") {
        if (unavailable) {
          if (failure === "network") await route.abort("failed");
          else
            await route.fulfill({
              status: 503,
              json: { detail: "Service unavailable" },
            });
          return;
        }
        settings = route.request().postDataJSON();
      }
      await route.fulfill({ json: settings });
    });
    await openWorkspace(page);
    await page.getByLabel("Account menu", { exact: true }).click();
    await page
      .getByRole("button", { name: "Switch to dark mode", exact: true })
      .click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await expect(page.locator("main").getByRole("alert")).toContainText(
      "Appearance changed on this device",
    );
    await expect(
      page.getByRole("button", { name: "Switch to light mode", exact: true }),
    ).toBeEnabled();

    await page.getByRole("button", { name: /Refresh/, exact: false }).click();
    await expect(
      page.getByRole("button", { name: /Refresh/, exact: false }),
    ).toBeEnabled();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await page.reload();
    await expect(page.getByLabel("Message Quantara")).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await expect
      .poll(() => page.evaluate(() => localStorage.getItem("quantara-theme")))
      .toBe("dark");

    unavailable = false;
    await page.getByLabel("Account menu", { exact: true }).click();
    await page
      .getByRole("button", { name: "Switch to light mode", exact: true })
      .click();
    await expect.poll(() => settings.theme).toBe("light");
    await expect(
      page.getByRole("button", { name: "Switch to dark mode", exact: true }),
    ).toBeEnabled();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await expect(page.locator("main").getByRole("alert")).toHaveCount(0);
    expect(settings.watchlist).toEqual(["NVDA"]);
  });
}
