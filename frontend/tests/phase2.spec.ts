import type { Page, Route } from "@playwright/test";
import { test, expect, goTo, openWorkspace } from "./fixtures";
import { entry, mockTimeline, mockWatches, runningChatJob } from "./mocks";

/**
 * The second round of the companion: the research-ideas routine, MCP servers
 * and statistical monitors in Settings, deep research in the composer, web
 * citations, suggested next steps, proposals, and the statistical tools.
 */

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, json: body });

const market = {
  id: "m1",
  name: "Daily bars",
  interval: "1d",
  source: "fixture",
  coverage: "2024",
  fixture: true,
  symbols: ["AAPL", "MSFT", "NVDA"],
  start: "2024-01-01",
  end: "2024-12-31",
  bars_count: 250,
  version: "1",
};
const withMarket = (page: Page) =>
  page.route("**/api/market", (r) => json(r, [market]));

test.describe("research ideas routine", () => {
  test("is listed in Settings with one line and a time", async ({ page }) => {
    await mockTimeline(page, []);
    await mockWatches(page, []);
    await page.goto("/#settings");
    const card = page.locator("li.routine").filter({
      has: page.getByRole("heading", { name: "Research ideas", exact: true }),
    });
    await expect(card).toBeVisible();
    await expect(card.locator(".routine-head p")).toHaveText(
      "Statistical ideas worth studying.",
    );
    await expect(card.getByLabel("Time of day")).toBeVisible();
    await expect(
      card.getByRole("switch", { name: "Research ideas" }),
    ).toBeVisible();
  });
});

type Server = {
  id: string;
  name: string;
  url: string;
  enabled: boolean;
  has_auth: boolean;
  status: "untested" | "connected" | "error";
  tools: { name: string; description: string }[];
  last_checked_at: string | null;
  last_error: string | null;
};

test.describe("MCP servers in Settings", () => {
  test("built-in sources, then add, test, switch off and remove a server", async ({
    page,
  }) => {
    await mockTimeline(page, []);
    await mockWatches(page, []);
    let servers: Server[] = [];
    const posts: Record<string, unknown>[] = [];
    const puts: Record<string, unknown>[] = [];
    await page.route("**/api/companion/mcp", async (route) => {
      if (route.request().method() === "POST") {
        const body = route.request().postDataJSON();
        posts.push(body);
        const made: Server = {
          id: "s1",
          name: body.name,
          url: body.url,
          enabled: true,
          has_auth: Boolean(body.auth_token),
          status: "untested",
          tools: [],
          last_checked_at: null,
          last_error: null,
        };
        servers = [made];
        return json(route, made);
      }
      return json(route, servers);
    });
    await page.route("**/api/companion/mcp/s1/test", (route) => {
      servers = servers.map((s) => ({
        ...s,
        status: "connected",
        last_checked_at: new Date().toISOString(),
        tools: [
          { name: "web_search_exa", description: "Search the web." },
          { name: "crawl", description: "Read a page." },
          { name: "company_research", description: "Look up a company." },
        ],
      }));
      return json(route, servers[0]);
    });
    await page.route("**/api/companion/mcp/s1", async (route) => {
      if (route.request().method() === "PUT") {
        puts.push(route.request().postDataJSON());
        servers = servers.map((s) => ({
          ...s,
          ...route.request().postDataJSON(),
        }));
        return json(route, servers[0]);
      }
      if (route.request().method() === "DELETE") {
        servers = [];
        return json(route, { removed: true });
      }
      return route.fallback();
    });

    await page.goto("/#settings");
    const section = page.locator('section[aria-labelledby="settings-sources"]');
    await expect(section).toBeVisible();
    // Built in, ready, and no key needed.
    const built = section.getByRole("list", { name: /Built in/ });
    await expect(built.getByRole("listitem")).toHaveText([
      "SEC EDGAR",
      "FRED",
      "arXiv",
      "Yahoo Finance",
    ]);
    await expect(section.getByText("No MCP servers yet.")).toBeVisible();

    // A preset fills the name and address; the token is never echoed back.
    await section.getByRole("button", { name: "Exa", exact: true }).click();
    await expect(section.getByLabel("Name", { exact: true })).toHaveValue(
      "Exa",
    );
    await expect(section.getByLabel("Address")).toHaveValue(
      "https://mcp.exa.ai/mcp",
    );
    await section.getByLabel("Token (optional)").fill("sk-very-secret");
    await section.getByRole("button", { name: "Add server" }).click();
    await expect
      .poll(() => posts)
      .toEqual([
        {
          name: "Exa",
          url: "https://mcp.exa.ai/mcp",
          auth_token: "sk-very-secret",
        },
      ]);
    const card = section.getByRole("listitem").filter({
      has: page.getByRole("heading", { name: "Exa", exact: true }),
    });
    await expect(card).toBeVisible();
    await expect(card).toContainText("Untested");
    await expect(card).toContainText("0 tools");
    await expect(card).toContainText("Token saved");
    await expect(page.locator("body")).not.toContainText("sk-very-secret");
    await expect(section.getByLabel("Token (optional)")).toHaveValue("");

    // Test connects and lists what the server offers.
    await card.getByRole("button", { name: /^Test/ }).click();
    await expect(card).toContainText("Connected");
    await expect(card).toContainText("3 tools");
    await card.locator("summary", { hasText: "Tools found" }).click();
    await expect(card.getByText("web_search_exa")).toBeVisible();

    // The switch says On or Off in words.
    await expect(card.getByRole("switch", { name: "Exa" })).toBeChecked();
    await card.getByRole("switch", { name: "Exa" }).click();
    await expect.poll(() => puts).toEqual([{ enabled: false }]);
    await expect(card).toContainText("Off");

    // Removing asks once.
    await card.getByRole("button", { name: /^Remove/ }).click();
    await expect(card).toContainText("Keep");
    await card.getByRole("button", { name: /^Yes, remove/ }).click();
    await expect(section.getByText("No MCP servers yet.")).toBeVisible();
  });

  test("an error is said in words and a failed add shows why", async ({
    page,
  }) => {
    await mockTimeline(page, []);
    await mockWatches(page, []);
    await page.route("**/api/companion/mcp", (route) =>
      route.request().method() === "POST"
        ? json(
            route,
            { detail: "The MCP server URL must start with http://" },
            400,
          )
        : json(route, [
            {
              id: "s9",
              name: "Local",
              url: "http://127.0.0.1:3333/mcp",
              enabled: true,
              has_auth: false,
              status: "error",
              tools: [],
              last_checked_at: new Date().toISOString(),
              last_error: "Connection refused",
            },
          ]),
    );
    await page.goto("/#settings");
    const section = page.locator('section[aria-labelledby="settings-sources"]');
    await expect(section.getByText("Error", { exact: true })).toBeVisible();
    await expect(section.getByText("Connection refused")).toBeVisible();
    await section.getByLabel("Name", { exact: true }).fill("Bad");
    await section.getByLabel("Address").fill("ftp://nope");
    await section.getByRole("button", { name: "Add server" }).click();
    await expect(
      section.getByRole("alert").filter({ hasText: "must start" }),
    ).toBeVisible();
  });
});

type Monitor = {
  id: string;
  name: string;
  kind: string;
  dataset_id: string;
  threshold: number;
  symbols: string[] | null;
  enabled: boolean;
  status: string;
  last_checked_at: string | null;
  last_triggered_at: string | null;
  last_period: string | null;
  last_value: number | null;
  last_error: string | null;
  created_at: string;
};

test.describe("statistical monitors in Settings", () => {
  test("list, add, check now, switch off and remove", async ({ page }) => {
    await mockTimeline(page, []);
    await mockWatches(page, []);
    await withMarket(page);
    const stamp = new Date().toISOString();
    let monitors: Monitor[] = [
      {
        id: "mo1",
        name: "Vol watch",
        kind: "volatility_regime",
        dataset_id: "m1",
        threshold: 75,
        symbols: null,
        enabled: true,
        status: "Watching",
        last_checked_at: stamp,
        last_triggered_at: null,
        last_period: null,
        last_value: 61.5,
        last_error: null,
        created_at: stamp,
      },
    ];
    const posts: Record<string, unknown>[] = [];
    const puts: Record<string, unknown>[] = [];
    await page.route("**/api/companion/monitors", (route) => {
      if (route.request().method() === "POST") {
        const body = route.request().postDataJSON();
        posts.push(body);
        const made: Monitor = {
          id: "mo2",
          name: body.name,
          kind: body.kind,
          dataset_id: body.dataset_id,
          threshold: body.threshold,
          symbols: body.symbols ?? null,
          enabled: true,
          status: "Watching",
          last_checked_at: null,
          last_triggered_at: null,
          last_period: null,
          last_value: null,
          last_error: null,
          created_at: stamp,
        };
        monitors = [...monitors, made];
        return json(route, made);
      }
      return json(route, monitors);
    });
    await page.route("**/api/companion/monitors/*/check", (route) => {
      const id = route.request().url().split("/").at(-2)!;
      const hit = id === "mo2";
      monitors = monitors.map((m) =>
        m.id === id
          ? {
              ...m,
              last_value: hit ? 0.91 : 62.1,
              status: hit ? "Triggered" : "Watching",
              last_checked_at: new Date().toISOString(),
            }
          : m,
      );
      const monitor = monitors.find((m) => m.id === id)!;
      return json(route, {
        monitor,
        entry: hit
          ? entry(
              40,
              "watch",
              "**Tech pair** correlation is 0.91.",
              {},
              "m40",
              0,
            )
          : null,
      });
    });
    await page.route("**/api/companion/monitors/mo*", (route) => {
      const id = route.request().url().split("/").at(-1)!;
      if (route.request().method() === "PUT") {
        puts.push(route.request().postDataJSON());
        monitors = monitors.map((m) =>
          m.id === id
            ? { ...m, ...route.request().postDataJSON(), status: "Paused" }
            : m,
        );
        return json(
          route,
          monitors.find((m) => m.id === id),
        );
      }
      if (route.request().method() === "DELETE") {
        monitors = monitors.filter((m) => m.id !== id);
        return json(route, { removed: true });
      }
      return route.fallback();
    });

    await page.goto("/#settings");
    const section = page.locator(
      'section[aria-labelledby="settings-monitors"]',
    );
    await expect(section).toBeVisible();
    const vol = section.getByRole("listitem").filter({
      has: page.getByRole("heading", { name: "Vol watch" }),
    });
    await expect(vol).toContainText("Volatility regime");
    await expect(vol).toContainText("Daily bars");
    await expect(vol).toContainText("Watching");
    await expect(vol).toContainText("75th percentile");
    await expect(vol).toContainText("Last value 61.5");

    // Check now says what happened, in words.
    await vol.getByRole("button", { name: /^Check now/ }).click();
    await expect(vol).toContainText("Nothing to report");
    await expect(vol).toContainText("Last value 62.1");

    // Add one: the kind sets a sensible threshold.
    await section
      .getByLabel("What to watch")
      .selectOption("correlation_threshold");
    await expect(section.getByLabel("Average correlation above")).toHaveValue(
      "0.8",
    );
    await section.getByLabel("Average correlation above").fill("0.85");
    await section.getByLabel("Symbols (optional)").fill("aapl, msft");
    await section.getByLabel("Name (optional)").fill("Tech pair");
    await section.getByRole("button", { name: "Add monitor" }).click();
    await expect
      .poll(() => posts)
      .toEqual([
        {
          name: "Tech pair",
          kind: "correlation_threshold",
          dataset_id: "m1",
          threshold: 0.85,
          symbols: ["AAPL", "MSFT"],
        },
      ]);
    const tech = section.getByRole("listitem").filter({
      has: page.getByRole("heading", { name: "Tech pair" }),
    });
    await expect(tech).toContainText("Correlation");
    await expect(tech).toContainText("AAPL, MSFT");
    await expect(tech).toContainText("Last value Not yet");
    await tech.getByRole("button", { name: /^Check now/ }).click();
    await expect(tech).toContainText("Alert posted.");
    await expect(tech).toContainText("Triggered");
    await expect(
      tech.getByRole("button", { name: "Show on Today" }),
    ).toBeVisible();

    // Switch off, then remove.
    await tech.getByRole("switch", { name: "Tech pair" }).click();
    await expect.poll(() => puts).toEqual([{ enabled: false }]);
    await expect(tech).toContainText("Paused");
    await tech.getByRole("button", { name: /^Remove/ }).click();
    await tech.getByRole("button", { name: /^Yes, remove/ }).click();
    await expect(tech).toHaveCount(0);
    await expect(vol).toBeVisible();
  });

  test("a cointegration monitor needs two symbols, and the server's reason is shown", async ({
    page,
  }) => {
    await mockTimeline(page, []);
    await mockWatches(page, []);
    await withMarket(page);
    await page.route("**/api/companion/monitors", (route) =>
      route.request().method() === "POST"
        ? json(
            route,
            { detail: "A cointegration monitor needs exactly two symbols" },
            400,
          )
        : json(route, []),
    );
    await page.goto("/#settings");
    const section = page.locator(
      'section[aria-labelledby="settings-monitors"]',
    );
    await expect(section.getByText("No monitors yet.")).toBeVisible();
    await section
      .getByLabel("What to watch")
      .selectOption("cointegration_zscore");
    await expect(section.getByLabel("Spread z-score beyond ±")).toHaveValue(
      "2",
    );
    await expect(section.getByLabel("Symbols (optional)")).toHaveAttribute(
      "required",
      "",
    );
    await section.getByLabel("Symbols (optional)").fill("AAPL");
    await section.getByRole("button", { name: "Add monitor" }).click();
    await expect(
      section.getByRole("alert").filter({ hasText: "exactly two symbols" }),
    ).toBeVisible();
  });
});

test.describe("deep research", () => {
  test("a pill in the composer sends the flag once and marks the reply", async ({
    page,
  }) => {
    await mockTimeline(page, [
      entry(1, "user", "Compare these two.", { job_id: "j1" }, "ask:1", 10),
      entry(
        2,
        "assistant",
        "Here is the comparison.",
        { deep_research: true, reply_to: "ask:1" },
        "reply:1",
        9,
      ),
      entry(3, "user", "And a quick one.", { job_id: "j3" }, "ask:3", 8),
      entry(
        4,
        "assistant",
        "Quick answer.",
        { reply_to: "ask:3" },
        "reply:3",
        7,
      ),
    ]);
    await mockWatches(page, []);
    await openWorkspace(page);

    // Only the deep reply carries the badge.
    await expect(page.locator("#entry-2 .deep-badge")).toHaveText(
      "Deep research",
    );
    await expect(page.locator("#entry-4 .deep-badge")).toHaveCount(0);

    const pill = page.getByRole("button", {
      name: "Deep research",
      exact: true,
    });
    await expect(pill).toHaveAttribute("aria-pressed", "false");
    await pill.click();
    await expect(pill).toHaveAttribute("aria-pressed", "true");
    await page.route("**/api/companion/messages", (r) =>
      json(r, runningChatJob({ phase: "generating" })),
    );
    const sent = page.waitForRequest(
      (r) =>
        r.method() === "POST" && r.url().endsWith("/api/companion/messages"),
    );
    await page
      .getByLabel("Message Quantara")
      .fill("Study the tech sector in depth.");
    await page.getByRole("button", { name: "Send message" }).click();
    const body = (await sent).postDataJSON();
    expect(body.deep_research).toBe(true);
    expect(body.message).toBe("Study the tech sector in depth.");
    // It is for that message only.
    await expect(pill).toHaveAttribute("aria-pressed", "false");
  });

  test("an ordinary message is not deep research", async ({ page }) => {
    await mockTimeline(page, []);
    await mockWatches(page, []);
    await openWorkspace(page);
    await page.route("**/api/companion/messages", (r) =>
      json(r, runningChatJob({ phase: "generating" })),
    );
    const sent = page.waitForRequest(
      (r) =>
        r.method() === "POST" && r.url().endsWith("/api/companion/messages"),
    );
    await page.getByLabel("Message Quantara").fill("Hello");
    await page.getByRole("button", { name: "Send message" }).click();
    expect((await sent).postDataJSON().deep_research).toBe(false);
  });
});

const webReply = () =>
  entry(
    2,
    "assistant",
    "Rates rose [web:abc123] and the note agrees [web:abc123], but [web:bad999] is unsafe.",
    {
      reply_to: "ask:1",
      web_sources: [
        {
          id: "abc123",
          title: "Fed holds rates",
          url: "https://example.com/fed?q=(1)&x=2",
          snippet: "The committee held.",
          server: "Exa",
          tool: "web_search_exa",
        },
        {
          id: "bad999",
          title: "Not a page",
          url: "javascript:alert(1)",
          snippet: "",
          server: "Exa",
          tool: "web_search_exa",
        },
      ],
      suggested_actions: [
        {
          label: "Check correlations",
          tool: "covariance",
          prompt: "Check the covariance of my dataset",
        },
        { label: "Simulate outcomes", tool: "monte_carlo", prompt: "" },
      ],
    },
    "reply:1",
    5,
  );
const asked = () =>
  entry(1, "user", "What did the Fed do?", { job_id: "j1" }, "ask:1", 6);

test.describe("web citations and next steps", () => {
  test("[web:…] becomes a safe link, and the sources sit under the reply", async ({
    page,
  }) => {
    await mockTimeline(page, [asked(), webReply()]);
    await mockWatches(page, []);
    await openWorkspace(page);
    const reply = page.locator("#entry-2");
    const links = reply.locator(".bubble-body a");
    await expect(links).toHaveCount(2);
    for (const i of [0, 1]) {
      await expect(links.nth(i)).toHaveText(/^Source \d+$/);
      await expect(links.nth(i)).toHaveAttribute("target", "_blank");
      await expect(links.nth(i)).toHaveAttribute("rel", /noreferrer/);
      await expect(links.nth(i)).toHaveAttribute(
        "href",
        /^https:\/\/example\.com\/fed\?q=%281%29&x=2$/,
      );
    }
    await expect(links.nth(0)).toHaveText("Source 1");
    // The unsafe address is never a link, whatever the text says.
    await expect(page.locator("a[href^='javascript:' i]")).toHaveCount(0);
    await expect(reply.locator(".bubble-body")).toContainText("[web:bad999]");

    const chips = reply.getByRole("list", { name: "Web sources" });
    await expect(chips.getByRole("link")).toHaveCount(1);
    await expect(chips.getByRole("link")).toContainText("Fed holds rates");
    await expect(chips.getByRole("link")).toContainText("Exa");
    await expect(chips.getByRole("link")).toHaveAttribute("target", "_blank");

    // The trail lists them too.
    await reply.locator("details.trail > summary").click();
    await expect(reply.locator(".trail-web")).toContainText("Fed holds rates");
    await expect(reply.locator("details.trail > summary")).toContainText(
      "2 web sources",
    );
  });

  test("a suggested step sends its prompt", async ({ page }) => {
    await mockTimeline(page, [asked(), webReply()]);
    await mockWatches(page, []);
    await openWorkspace(page);
    await page.route("**/api/companion/messages", (r) =>
      json(r, runningChatJob({ phase: "generating" })),
    );
    const sent = page.waitForRequest(
      (r) =>
        r.method() === "POST" && r.url().endsWith("/api/companion/messages"),
    );
    const steps = page.getByRole("list", { name: "Suggested next steps" });
    await expect(steps.getByRole("button")).toHaveText([
      "Check correlations",
      "Simulate outcomes",
    ]);
    await steps.getByRole("button", { name: "Check correlations" }).click();
    expect((await sent).postDataJSON().message).toBe(
      "Check the covariance of my dataset",
    );
  });

  test("a step with no prompt opens its tool, and only the newest reply offers steps", async ({
    page,
  }) => {
    await mockTimeline(page, [
      asked(),
      webReply(),
      entry(3, "user", "Thanks.", { job_id: "j3" }, "ask:3", 3),
      entry(4, "assistant", "You're welcome.", {}, "reply:3", 2),
    ]);
    await mockWatches(page, []);
    await openWorkspace(page);
    // The newest reply has none, so none are offered at all.
    await expect(
      page.getByRole("list", { name: "Suggested next steps" }),
    ).toHaveCount(0);

    await mockTimeline(page, [asked(), webReply()]);
    await page.reload();
    await expect(
      page.getByRole("textbox", { name: "Message Quantara" }),
    ).toBeVisible();
    await page
      .getByRole("list", { name: "Suggested next steps" })
      .getByRole("button", { name: "Simulate outcomes" })
      .click();
    await expect(page).toHaveURL(/#tools\/monte-carlo$/);
    await expect(
      page.getByRole("region", { name: "Monte Carlo stress", exact: true }),
    ).toBeVisible();
  });

  test("research ideas join the suggestion chips, and a chip asks about it", async ({
    page,
  }) => {
    await mockTimeline(page, [
      asked(),
      entry(2, "assistant", "Fine.", {}, "r", 5),
    ]);
    await mockWatches(page, []);
    await page.route("**/api/companion/ideas", (r) =>
      json(r, {
        ideas: [
          {
            id: "i1",
            kind: "regime_alert",
            title: "Correlations are spiking across your symbols",
            summary: "Average pairwise correlation rose.",
            metric_label: "0.82 vs 0.55",
            symbols: ["AAPL", "MSFT"],
            dataset_id: "m1",
            score: 0.9,
            action: {
              tool: "regime",
              prompt: "Analyze the current volatility regime",
            },
          },
          {
            id: "i2",
            kind: "fat_tails",
            title: "Fat tails in NVDA",
            summary: "Kurtosis is high.",
            metric_label: "kurtosis 7.1",
            symbols: ["NVDA"],
            dataset_id: "m1",
            score: 0.5,
            action: {
              tool: "distribution",
              prompt: "Analyze tail risk in NVDA",
            },
          },
          {
            id: "i3",
            kind: "hrp_opportunity",
            title: "A third idea",
            summary: "Never shown.",
            metric_label: "x",
            symbols: [],
            dataset_id: null,
            score: 0.1,
            action: { tool: "hrp", prompt: "Compare HRP" },
          },
        ],
        uses_fixture: false,
        screened_datasets: 1,
        disclaimer: "Research only.",
      }),
    );
    await page.route("**/api/portfolios", (r) => json(r, []));
    await page.route("**/api/market", (r) => json(r, [market]));
    await openWorkspace(page);
    const list = page.getByRole("list", { name: "Suggestions" });
    // Set-up nudges come first; the ideas fill what room is left.
    await expect(list.getByRole("button")).toHaveCount(3);
    await expect(list.getByRole("button").nth(0)).toContainText(
      "Create your first portfolio",
    );
    await expect(list.getByRole("button").nth(1)).toContainText(
      "Set a market watch",
    );
    await expect(list.getByRole("button").nth(2)).toContainText(
      "Correlations are spiking",
    );
    await expect(list.getByRole("button").nth(2)).toContainText("0.82 vs 0.55");
    await page.route("**/api/companion/messages", (r) =>
      json(r, runningChatJob({ phase: "generating" })),
    );
    const sent = page.waitForRequest(
      (r) =>
        r.method() === "POST" && r.url().endsWith("/api/companion/messages"),
    );
    await list.getByRole("button").nth(2).click();
    expect((await sent).postDataJSON().message).toBe(
      "Analyze the current volatility regime",
    );
  });

  test("an odd ideas reply is ignored without an error", async ({ page }) => {
    await mockTimeline(page, [
      asked(),
      entry(2, "assistant", "Fine.", {}, "r", 5),
    ]);
    await mockWatches(page, []);
    await page.route("**/api/companion/ideas", (r) => json(r, "not an object"));
    await openWorkspace(page);
    await expect(page.locator("main").getByRole("alert")).toHaveCount(0);
    await page.route("**/api/companion/proposals*", (r) =>
      json(r, { nope: 1 }),
    );
    await page.reload();
    await expect(
      page.getByRole("textbox", { name: "Message Quantara" }),
    ).toBeVisible();
    await expect(page.locator("main").getByRole("alert")).toHaveCount(0);
    await expect(page.locator(".proposals")).toHaveCount(0);
  });
});

test.describe("proposals", () => {
  const proposal = (id: string, title: string, summary: string) => ({
    id,
    action_type: "create_watch",
    title,
    summary,
    arguments: {},
    source_entry_id: null,
    status: "pending",
    created_at: new Date().toISOString(),
    resolved_at: null,
    job_id: null,
    result_id: null,
    result_summary: null,
    error: null,
  });

  test("approve and dismiss are one tap, just above the message box", async ({
    page,
  }) => {
    await mockTimeline(page, [
      asked(),
      entry(2, "assistant", "Fine.", {}, "r", 5),
    ]);
    await mockWatches(page, []);
    let pending = [
      proposal(
        "p1",
        "Watch AMD below 3%",
        "Alert me if AMD falls 3% in a day.",
      ),
      proposal("p2", "Fetch NVDA history", "Download daily bars."),
    ];
    const called: string[] = [];
    await page.route("**/api/companion/proposals*", (r) =>
      r.request().method() === "GET" ? json(r, pending) : r.fallback(),
    );
    await page.route("**/api/companion/proposals/p1/approve", (r) => {
      called.push("approve p1");
      pending = pending.filter((p) => p.id !== "p1");
      return json(r, {
        ...proposal("p1", "Watch AMD below 3%", ""),
        status: "approved",
        result_summary: "Watching AMD.",
      });
    });
    await page.route("**/api/companion/proposals/p2/dismiss", (r) => {
      called.push("dismiss p2");
      pending = pending.filter((p) => p.id !== "p2");
      return json(r, {
        ...proposal("p2", "Fetch NVDA history", ""),
        status: "dismissed",
      });
    });
    await openWorkspace(page);
    const cards = page.getByRole("region", { name: "Waiting for your OK" });
    await expect(cards.getByRole("listitem")).toHaveCount(2);
    await expect(cards).toContainText("Watch AMD below 3%");
    await expect(cards).toContainText("Download daily bars.");
    // Directly above the composer.
    const above = (await cards.boundingBox())!;
    const composer = (await page.locator(".composer").boundingBox())!;
    expect(above.y + above.height).toBeLessThanOrEqual(composer.y + 1);

    await cards.getByRole("button", { name: /^Approve Watch AMD/ }).click();
    await expect(cards.getByRole("listitem")).toHaveCount(1);
    await expect(page.getByText("Approved. Watching AMD.")).toBeVisible();
    await cards.getByRole("button", { name: /^Dismiss Fetch NVDA/ }).click();
    await expect(cards).toHaveCount(0);
    expect(called).toEqual(["approve p1", "dismiss p2"]);
  });

  test("a failed approval stays on the card with its reason", async ({
    page,
  }) => {
    await mockTimeline(page, [
      asked(),
      entry(2, "assistant", "Fine.", {}, "r", 5),
    ]);
    await mockWatches(page, []);
    await page.route("**/api/companion/proposals*", (r) =>
      r.request().method() === "GET"
        ? json(r, [proposal("p1", "Run a backtest", "Replay the strategy.")])
        : r.fallback(),
    );
    await page.route("**/api/companion/proposals/p1/approve", (r) =>
      json(r, { detail: "The dataset is no longer available" }, 400),
    );
    await openWorkspace(page);
    const cards = page.getByRole("region", { name: "Waiting for your OK" });
    await cards.getByRole("button", { name: /^Approve/ }).click();
    await expect(cards.getByRole("alert")).toContainText(
      "dataset is no longer available",
    );
    await expect(cards.getByRole("listitem")).toHaveCount(1);
    await expect(cards.getByRole("button", { name: /^Approve/ })).toBeEnabled();
  });
});

test.describe("statistical tools and data sources", () => {
  test("they are listed in two groups and searchable", async ({ page }) => {
    await mockTimeline(page, []);
    await page.goto("/#tools");
    const stats = page.locator(
      'section[aria-labelledby="group-Quant & statistics"]',
    );
    await expect(stats.locator(".tool-row")).toHaveCount(7);
    await expect(stats.locator(".tool-row strong")).toHaveText([
      "Covariance & PCA",
      "Return distribution",
      "Pairs & cointegration",
      "Volatility regime",
      "Monte Carlo stress",
      "Hierarchical weights",
      "Adaptive allocation",
    ]);
    const data = page.locator('section[aria-labelledby="group-Data sources"]');
    await expect(data.locator(".tool-row strong")).toHaveText([
      "SEC EDGAR filings",
      "FRED macro data",
      "arXiv quant papers",
      "Company fundamentals",
    ]);
    await page.getByPlaceholder("Search tools…").fill("engle");
    await expect(page.locator(".tool-row")).toHaveCount(1);
    await page.getByPlaceholder("Search tools…").press("Enter");
    await expect(
      page.getByRole("region", { name: "Pairs & cointegration", exact: true }),
    ).toBeVisible();
  });

  test("a statistical tool runs and leads with what stands out", async ({
    page,
  }) => {
    await mockTimeline(page, []);
    await mockWatches(page, []);
    await withMarket(page);
    let jobs: unknown[] = [];
    const stamp = new Date().toISOString();
    const base = {
      id: "q1",
      operation: "cointegration",
      arguments: {},
      progress: 1,
      message: "Done",
      created_at: stamp,
      updated_at: stamp,
      error: null,
      details: {},
    };
    const result = {
      symbol_a: "AAPL",
      symbol_b: "MSFT",
      observations: 250,
      hedge_ratio: 0.91,
      half_life_days: 12.4,
      current_zscore: 1.8,
      cointegrated_5pct: true,
      critical_values: { "1pct": -3.9, "5pct": -3.34 },
      statistical_takeaways: [
        "AAPL and MSFT look cointegrated at the 5% level.",
        "The spread's half-life is about 12 days.",
      ],
      definitions: { hedge_ratio: "OLS slope" },
    };
    await page.route("**/api/jobs?include_results=false", (r) => json(r, jobs));
    await page.route("**/api/jobs/q1", (r) =>
      json(r, { ...base, status: "complete", result }),
    );
    let body: unknown;
    await page.route("**/api/quant/cointegration", (r) => {
      body = r.request().postDataJSON();
      jobs = [{ ...base, status: "complete", result: null }];
      return json(r, { ...base, status: "queued", progress: 0, result: null });
    });
    await page.goto("/#tools/cointegration");
    await expect(
      page.getByRole("button", { name: "Test the pair" }),
    ).toBeVisible();
    await expect(page.getByLabel("First symbol")).toHaveValue("AAPL");
    await expect(page.getByLabel("Second symbol")).toHaveValue("MSFT");
    await page.getByRole("button", { name: "Test the pair" }).click();
    const out = page.getByRole("region", { name: "Result", exact: true });
    await expect(out).toBeVisible();
    expect(body).toEqual({
      dataset_id: "m1",
      symbol_a: "AAPL",
      symbol_b: "MSFT",
    });
    const stands = out.getByRole("region", { name: "What stands out" });
    await expect(stands.getByRole("listitem")).toHaveText([
      "AAPL and MSFT look cointegrated at the 5% level.",
      "The spread's half-life is about 12 days.",
    ]);
    // Takeaways lead; the numbers follow.
    const order = await out.evaluate((el) => {
      const a = el.querySelector(".takeaways")!.getBoundingClientRect().top;
      const b = el.querySelector(".quant-metrics")!.getBoundingClientRect().top;
      return a < b;
    });
    expect(order).toBe(true);
    await expect(out.locator(".quant-metrics")).toContainText("Hedge ratio");
    await expect(out.locator(".quant-metrics")).toContainText("0.91");
    await expect(out.locator(".quant-metrics")).toContainText("Yes");
  });

  test("a data source shows safe links only", async ({ page }) => {
    await mockTimeline(page, []);
    await mockWatches(page, []);
    let jobs: unknown[] = [];
    const stamp = new Date().toISOString();
    const base = {
      id: "s1",
      operation: "sec_filings",
      arguments: {},
      progress: 1,
      message: "Done",
      created_at: stamp,
      updated_at: stamp,
      error: null,
      details: {},
    };
    const result = {
      symbol: "AAPL",
      company_name: "Apple Inc.",
      filings: [
        {
          form: "10-K",
          filing_date: "2025-10-31",
          description: "Annual report",
          url: "https://www.sec.gov/Archives/edgar/data/320193/x.htm",
        },
        {
          form: "8-K",
          filing_date: "2025-11-01",
          description: "Unsafe address",
          url: "javascript:alert(1)",
        },
      ],
      sources: [
        {
          title: "SEC EDGAR: Apple Inc.",
          url: "https://www.sec.gov/cgi-bin/browse-edgar?CIK=320193",
          snippet: "Recent filings.",
          provider: "sec",
        },
      ],
    };
    await page.route("**/api/jobs?include_results=false", (r) => json(r, jobs));
    await page.route("**/api/jobs/s1", (r) =>
      json(r, { ...base, status: "complete", result }),
    );
    let body: unknown;
    await page.route("**/api/sources/sec", (r) => {
      body = r.request().postDataJSON();
      jobs = [{ ...base, status: "complete", result: null }];
      return json(r, { ...base, status: "queued", progress: 0, result: null });
    });
    await page.goto("/#tools/sec-filings");
    await page.getByLabel("Ticker").fill("aapl");
    await page.getByRole("button", { name: "Find filings" }).click();
    const out = page.getByRole("region", { name: "Result", exact: true });
    await expect(out).toContainText("Apple Inc.");
    expect(body).toEqual({
      symbol: "AAPL",
      forms: ["10-K", "10-Q", "8-K"],
      limit: 8,
    });
    const good = out.getByRole("link", { name: /^10-K · 2025-10-31/ });
    await expect(good).toHaveAttribute("target", "_blank");
    await expect(good).toHaveAttribute("rel", /noreferrer/);
    await expect(
      out.getByRole("link", { name: /^SEC EDGAR: Apple Inc\./ }),
    ).toBeVisible();
    await expect(out.getByText("8-K · 2025-11-01")).toBeVisible();
    await expect(out.getByRole("link", { name: /8-K/ })).toHaveCount(0);
    await expect(page.locator("a[href^='javascript:' i]")).toHaveCount(0);
  });

  test("a tool that needs prices points to adding them", async ({ page }) => {
    await mockTimeline(page, []);
    await mockWatches(page, []);
    await page.route("**/api/market", (r) => json(r, []));
    await page.goto("/#tools/hrp");
    await expect(
      page.getByText("Add a price history to run this."),
    ).toBeVisible();
    await page.getByRole("button", { name: "Import price history" }).click();
    await expect(page).toHaveURL(/#tools\/market-import$/);
  });
});

test("the Tools screen is reachable from the sidebar with the new groups", async ({
  page,
}) => {
  await mockTimeline(page, []);
  await openWorkspace(page);
  await goTo(page, "Tools");
  await expect(
    page.getByRole("heading", { name: "Quant & statistics" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Data sources" }),
  ).toBeVisible();
});
