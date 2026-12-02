import { expect, test } from "@playwright/test";
import {
  buildBriefing,
  entryLabel,
  entryTitle,
  isProactive,
  lastCatchUp,
  retryableJob,
  type BriefEntry,
  type BriefInput,
  type BriefJob,
  type BriefWatch,
} from "../lib/briefing";

const entry = (
  id: number,
  role: string,
  content = "Something happened.",
  meta: Record<string, unknown> = {},
): BriefEntry => ({ id, role, content, meta });
const job = (p: Partial<BriefJob> & { id: string }): BriefJob => ({
  operation: "backtest",
  status: "complete",
  message: "",
  progress: 1,
  created_at: "2026-01-01T10:00:00Z",
  ...p,
});
const watch = (p: Partial<BriefWatch> = {}): BriefWatch => ({
  id: "w1",
  symbol: "AMD",
  direction: "below",
  percent: 3,
  enabled: true,
  status: "Watching",
  ...p,
});
// A fully set-up account with nothing to suggest.
const settled: BriefInput = {
  entries: [entry(1, "user"), entry(2, "assistant")],
  loaded: true,
  arrived: [],
  arrivedCount: 0,
  jobs: [],
  watches: [watch()],
  portfolios: 1,
  holdings: 2,
  datasets: 1,
  strategies: 1,
};

test("a new account is welcomed without any invented activity", () => {
  const b = buildBriefing({
    ...settled,
    entries: [],
    watches: [],
    portfolios: 0,
    holdings: 0,
    datasets: 0,
  });
  expect(b.mode).toBe("first-run");
  expect(b.headline).toBe("What are we researching?");
  expect(b.arrivals).toEqual([]);
  expect(b.working).toEqual([]);
  expect(b.watching).toEqual([]);
});

test("nothing new is reported calmly, not padded", () => {
  const b = buildBriefing(settled);
  expect(b.mode).toBe("quiet");
  expect(b.headline).toBe("All quiet.");
  expect(b.lead).toContain("Nothing new");
  expect(b.arrivals).toEqual([]);
  expect(b.suggestions).toEqual([]);
});

test("what the inbox reported is listed newest first, labelled by kind", () => {
  const arrived = [
    entry(2, "watch", "AMD fell 3%"),
    entry(4, "brief", "Closing brief", { routine: "closing_brief" }),
    entry(5, "watch", "A position grew", { routine: "portfolio_check" }),
  ];
  const b = buildBriefing({ ...settled, arrived, arrivedCount: 3 });
  expect(b.mode).toBe("arrived");
  expect(b.headline).toBe("3 updates since you were last here.");
  expect(b.lead).toBe("1 price alert, 1 brief, 1 other update");
  expect(b.arrivals.map((a) => [a.id, a.kind, a.label])).toEqual([
    [5, "update", "Portfolio check"],
    [4, "brief", "Closing brief"],
    [2, "alert", "Price alert"],
  ]);
  // The reason for "Catch me up" counts them too.
  const catchUp = b.suggestions.find((s) => s.id === "catch-up");
  expect(catchUp?.reason).toContain("3 updates since you were last here");
});

test("a routine's post is named after the routine, not after its role", () => {
  expect(entryLabel(entry(1, "brief", "", { routine: "morning_brief" }))).toBe(
    "Morning brief",
  );
  expect(entryLabel(entry(1, "brief", "", { routine: "weekly_review" }))).toBe(
    "Weekly review",
  );
  expect(entryLabel(entry(1, "watch", "", { routine: "cash_flow" }))).toBe(
    "Cash-flow notice",
  );
  expect(entryLabel(entry(1, "assistant", "", { routine: "follow_up" }))).toBe(
    "Follow-up",
  );
  expect(entryLabel(entry(1, "watch"))).toBe("Price alert");
  // An unknown routine name does not pass itself off as a label.
  expect(entryLabel(entry(1, "assistant", "", { routine: "mystery" }))).toBe(
    "Update",
  );
});

test("the marmot reaching out is defined as the inbox defines it", () => {
  expect(isProactive(entry(1, "watch"))).toBe(true);
  expect(isProactive(entry(1, "brief"))).toBe(true);
  expect(isProactive(entry(1, "assistant", "", { routine: "follow_up" }))).toBe(
    true,
  );
  // Replies, questions and finished jobs are not "reaching out".
  expect(isProactive(entry(1, "assistant"))).toBe(false);
  expect(isProactive(entry(1, "user"))).toBe(false);
  expect(isProactive(entry(1, "action", "", { job_id: "j" }))).toBe(false);
  expect(isProactive(entry(1, "assistant", "", { routine: "mystery" }))).toBe(
    false,
  );
});
test("a delivered catch-up moves the cursor", () => {
  const entries = [
    entry(1, "watch"),
    entry(2, "assistant", "Recap", { catch_up_through: 1 }),
    entry(3, "brief"),
  ];
  expect(lastCatchUp(entries)).toBe(1);
  expect(lastCatchUp([entry(1, "user")])).toBe(0);
});

test("long lists show the latest few and count the rest", () => {
  const arrived = Array.from({ length: 5 }, (_, i) => entry(i + 1, "watch"));
  // The inbox lists at most five and says how many there are in all.
  const b = buildBriefing({ ...settled, arrived, arrivedCount: 9 });
  expect(b.arrivals).toHaveLength(4);
  expect(b.moreArrivals).toBe(5);
  expect(b.headline).toBe("9 updates since you were last here.");
  expect(b.lead).toBe("5 price alerts, and 4 earlier");
});

test("running jobs and enabled watches are listed with their state", () => {
  const b = buildBriefing({
    ...settled,
    jobs: [
      job({
        id: "a",
        operation: "backtest",
        status: "running",
        message: "Bar 40 of 200",
        progress: 0.2,
      }),
      job({ id: "b", operation: "paper_poll", status: "running" }),
      job({ id: "c", status: "complete" }),
    ],
    watches: [
      watch({ id: "w1", symbol: "AMD" }),
      watch({ id: "w2", symbol: "TSLA", enabled: false }),
      watch({
        id: "w3",
        symbol: "NVDA",
        status: "Price feed stale or unavailable",
      }),
    ],
  });
  expect(b.working.map((w) => w.id)).toEqual(["a"]);
  expect(b.working[0].message).toBe("Bar 40 of 200");
  expect(b.watching.map((w) => [w.symbol, w.stale])).toEqual([
    ["AMD", false],
    ["NVDA", true],
  ]);
  expect(b.mode).toBe("working");
  expect(b.lead).toContain("Watching 2 symbols");
});

test("suggestions come from real state, in a fixed order", () => {
  const empty = buildBriefing({
    ...settled,
    portfolios: 0,
    holdings: 0,
    datasets: 0,
    watches: [],
  });
  expect(empty.suggestions.map((s) => s.id)).toEqual([
    "create-portfolio",
    "market-history",
    "first-watch",
  ]);
  expect(empty.suggestions[0].action).toEqual({
    kind: "tool",
    tool: "portfolio-create",
  });

  const noHoldings = buildBriefing({ ...settled, holdings: 0 });
  expect(noHoldings.suggestions.map((s) => s.id)).toEqual(["import-holdings"]);
  expect(noHoldings.suggestions[0].action).toEqual({
    kind: "tool",
    tool: "ledger",
  });

  // Watches not loaded yet: no claim either way.
  expect(buildBriefing({ ...settled, watches: null }).suggestions).toEqual([]);
});

test("a stale price feed and a failed job each get a suggestion", () => {
  const b = buildBriefing({
    ...settled,
    watches: [
      watch({ symbol: "NVDA", status: "Price feed stale or unavailable" }),
    ],
    jobs: [
      job({
        id: "f",
        operation: "train",
        status: "failed",
        error: "Out of memory",
        created_at: "2026-01-02T10:00:00Z",
      }),
    ],
    entries: [entry(1, "user"), entry(2, "watch")],
    arrived: [entry(2, "watch")],
    arrivedCount: 1,
  });
  expect(b.suggestions.map((s) => s.id)).toEqual([
    "retry-f",
    "catch-up",
    "stale-w1",
  ]);
  expect(b.suggestions[0]).toMatchObject({
    title: "Retry train",
    action: { kind: "retry", jobId: "f" },
  });
  expect(b.suggestions[0].reason).toContain("Out of memory");
  expect(b.suggestions[1].action).toEqual({ kind: "catch-up" });
  expect(b.suggestions[2].title).toBe("Check the NVDA price feed");
});

test("a failure that was rerun successfully is not offered again", () => {
  const failed = job({
    id: "f",
    status: "failed",
    created_at: "2026-01-02T10:00:00Z",
  });
  expect(retryableJob([failed])?.id).toBe("f");
  expect(
    retryableJob([
      failed,
      job({ id: "g", status: "complete", created_at: "2026-01-03T10:00:00Z" }),
    ]),
  ).toBeUndefined();
  // Chat failures are retried from their own question instead.
  expect(
    retryableJob([job({ id: "c", operation: "chat", status: "failed" })]),
  ).toBeUndefined();
});

test("at most four suggestions are shown", () => {
  const b = buildBriefing({
    ...settled,
    portfolios: 0,
    holdings: 0,
    datasets: 0,
    watches: [watch({ status: "Price feed stale or unavailable" })],
    jobs: [job({ id: "f", status: "failed" })],
    entries: [entry(1, "watch")],
    arrived: [entry(1, "watch")],
    arrivedCount: 1,
  });
  expect(b.suggestions).toHaveLength(4);
});

test("an unloaded timeline stays in a loading state", () => {
  const b = buildBriefing({ ...settled, loaded: false, entries: [] });
  expect(b.mode).toBe("loading");
  expect(b.arrivals).toEqual([]);
});

test("entry titles drop markdown and citation tags", () => {
  expect(entryTitle("**AMD** fell 3.4% [report:abc]\n\nMore detail")).toBe(
    "AMD fell 3.4%",
  );
  expect(entryTitle("# Heading\nBody")).toBe("Heading");
  expect(entryTitle("x".repeat(200), 20)).toHaveLength(20);
});
