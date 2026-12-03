import type { Page, Route } from "@playwright/test";

export type TimelineEntry = {
  id: number;
  key: string;
  role: string;
  content: string;
  meta: Record<string, unknown>;
  created_at?: string;
};

/** Builds a timeline entry; `minutesAgo` sets a recent `created_at`. */
export function entry(
  id: number,
  role: string,
  content: string,
  meta: Record<string, unknown> = {},
  key = role + ":" + id,
  minutesAgo = 5,
): TimelineEntry {
  return {
    id,
    key,
    role,
    content,
    meta,
    created_at: new Date(Date.now() - minutesAgo * 60_000).toISOString(),
  };
}

/** The server's rule for what the inbox holds. */
const proactive = (e: TimelineEntry) =>
  e.role === "watch" ||
  e.role === "brief" ||
  typeof e.meta.routine === "string";

/**
 * Serves a fixed timeline, and the inbox that goes with it: the proactive
 * entries after `seenThrough`, newest first (five at most), and a "seen"
 * endpoint that only moves forward. The returned object can be changed during
 * a test (push to `entries`) to simulate something arriving; `seenCalls` lists
 * the ids the page marked as seen.
 */
export async function mockTimeline(
  page: Page,
  initial: TimelineEntry[],
  options: { seenThrough?: number } = {},
) {
  const state = {
    entries: [...initial],
    seenThrough: options.seenThrough ?? 0,
    seenCalls: [] as number[],
  };
  const inbox = () => {
    const unseen = state.entries
      .filter((e) => proactive(e) && e.id > state.seenThrough)
      .sort((a, b) => b.id - a.id);
    return {
      unseen_count: unseen.length,
      last_seen_id: state.seenThrough || null,
      entries: unseen.slice(0, 5),
    };
  };
  await page.route("**/api/companion/inbox", (route: Route) =>
    route.fulfill({ json: inbox() }),
  );
  // Research ideas and proposals come from the account's recorded data, which
  // other tests change. A test about them registers its own route later, which
  // takes precedence over these quiet defaults.
  await page.route("**/api/companion/ideas", (route: Route) =>
    route.fulfill({
      json: {
        ideas: [],
        uses_fixture: false,
        screened_datasets: 0,
        disclaimer: "",
      },
    }),
  );
  await page.route("**/api/companion/proposals*", (route: Route) =>
    route.request().method() === "GET"
      ? route.fulfill({ json: [] })
      : route.fallback(),
  );
  await page.route("**/api/companion/inbox/seen", (route: Route) => {
    const id = Number(route.request().postDataJSON().entry_id);
    state.seenCalls.push(id);
    state.seenThrough = Math.max(state.seenThrough, id);
    return route.fulfill({ json: inbox() });
  });
  await page.route("**/api/companion/timeline*", (route: Route) => {
    const url = new URL(route.request().url());
    const after = url.searchParams.has("after")
      ? Number(url.searchParams.get("after"))
      : -1;
    return route.fulfill({
      json: {
        entries: state.entries.filter((e) => e.id > after),
        before: null,
      },
    });
  });
  return state;
}

export type MockWatch = {
  id: string;
  symbol: string;
  direction: "above" | "below";
  percent: number;
  enabled: boolean;
  status: string;
  observed_at?: string | null;
};

export function mockWatches(page: Page, watches: MockWatch[]) {
  return page.route("**/api/companion/watches", (route) =>
    route.request().method() === "GET"
      ? route.fulfill({ json: watches })
      : route.fallback(),
  );
}

/** A chat job as the API returns it while it is running. */
export function runningChatJob(details: Record<string, unknown> = {}) {
  const stamp = new Date().toISOString();
  return {
    id: "live-reply-test",
    operation: "chat",
    arguments: {},
    status: "running",
    progress: 0.4,
    message: "Reviewing the evidence",
    created_at: stamp,
    updated_at: stamp,
    error: null,
    result: null,
    details,
  };
}

/** Serves the SSE stream and job list for a running job, as the app reads them. */
export async function mockRunningJob(
  page: Page,
  job: ReturnType<typeof runningChatJob>,
) {
  await page.route("**/api/jobs?include_results=false", (route) =>
    route.fulfill({ json: [job] }),
  );
  await page.route("**/api/jobs/" + job.id + "/events*", (route) =>
    route.fulfill({
      contentType: "text/event-stream",
      body: "data: " + JSON.stringify(job) + "\n\n",
    }),
  );
}

/** WCAG relative luminance and contrast ratio for two `rgb()` strings. */
export function contrast(a: string, b: string) {
  const channels = (css: string) => {
    const m = css.match(/rgba?\(([^)]+)\)/);
    if (!m) throw new Error("Not an rgb colour: " + css);
    return m[1]
      .split(/[ ,/]+/)
      .slice(0, 3)
      .map(Number);
  };
  const luminance = (css: string) => {
    const [r, g, b] = channels(css).map((v) => {
      const c = v / 255;
      return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}
