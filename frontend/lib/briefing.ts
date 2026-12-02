import type { ToolId } from "./research-tools";
import { routineLabels, routineOf } from "./routines";

/**
 * What the marmot reports on Today. Everything here is derived from records
 * the app already loads; nothing is invented. What counts as new comes from
 * the backend inbox (see `use-arrivals.ts`), passed in as `arrived`.
 */

export interface BriefEntry {
  id: number;
  role: string;
  content: string;
  meta: Record<string, unknown>;
  created_at?: string;
}
export interface BriefJob {
  id: string;
  operation: string;
  status: string;
  message: string;
  progress: number;
  created_at?: string;
  error?: string | null;
}
export interface BriefWatch {
  id: string;
  symbol: string;
  direction: string;
  percent: number;
  enabled: boolean;
  status: string;
  observed_at?: string | null;
}

export type SuggestionAction =
  | { kind: "tool"; tool: ToolId }
  | { kind: "catch-up" }
  | { kind: "retry"; jobId: string };

export interface Suggestion {
  id: string;
  title: string;
  reason: string;
  action: SuggestionAction;
}
export interface Arrival {
  id: number;
  kind: "alert" | "brief" | "result" | "update";
  label: string;
  title: string;
  /** When the entry was posted. */
  at?: string;
}
export interface Watching {
  id: string;
  symbol: string;
  rule: string;
  status: string;
  stale: boolean;
}
export interface Working {
  id: string;
  operation: string;
  message: string;
  progress: number;
}

export interface BriefInput {
  entries: BriefEntry[];
  /** True once the first timeline page has loaded. */
  loaded: boolean;
  /** What the inbox reported since the user was last here, oldest first. */
  arrived: BriefEntry[];
  /** How many arrived in all, which can be more than `arrived` lists. */
  arrivedCount: number;
  jobs: BriefJob[];
  /** Null while the watches have not been loaded. */
  watches: BriefWatch[] | null;
  portfolios: number;
  /** Positions in the active portfolio. */
  holdings: number;
  datasets: number;
  strategies: number;
}

export interface Briefing {
  mode: "loading" | "first-run" | "working" | "arrived" | "quiet";
  headline: string;
  lead: string;
  arrivals: Arrival[];
  /** Arrivals beyond the ones listed. */
  moreArrivals: number;
  working: Working[];
  watching: Watching[];
  suggestions: Suggestion[];
}

const proactiveRoles: Record<string, [Arrival["kind"], string]> = {
  watch: ["alert", "Price alert"],
  brief: ["brief", "Closing brief"],
  action: ["result", "Research result"],
};
/**
 * Entries that are the marmot reaching out on its own (price alerts, briefs
 * and routine posts), rather than a question, an answer or a finished job.
 * This is the same rule the inbox uses on the server.
 */
export const isProactive = (e: Pick<BriefEntry, "role" | "meta">) =>
  e.role === "watch" || e.role === "brief" || Boolean(routineOf(e.meta));

/** What an entry is called in the feed: its routine, or its kind of entry. */
export function entryLabel(e: Pick<BriefEntry, "role" | "meta">) {
  const routine = routineOf(e.meta);
  return routine
    ? routineLabels[routine]
    : (proactiveRoles[e.role]?.[1] ?? String(e.meta.title ?? "Update"));
}

const MAX_ARRIVALS = 4;
const MAX_SUGGESTIONS = 4;

/** The first line of an entry, without markdown marks or citation tags. */
export function entryTitle(content: string, max = 96) {
  const line =
    content
      .replace(
        /\[(?:doc|report|backtest|dataset|portfolio|entry):[^\]]+\]/g,
        "",
      )
      .split("\n")
      .map((l) =>
        l
          .replace(/^[#>*\-\s]+/, "")
          .replace(/[*_`]/g, "")
          .trim(),
      )
      .find(Boolean) || "";
  return line.length > max ? line.slice(0, max - 1).trimEnd() + "…" : line;
}

export function arrivalFor(entry: BriefEntry): Arrival {
  const routine = routineOf(entry.meta);
  const [roleKind] = proactiveRoles[entry.role] ?? ["update" as const];
  // A routine's own posts are briefs or updates; "alert" is for price moves.
  const kind: Arrival["kind"] = routine
    ? entry.role === "brief"
      ? "brief"
      : "update"
    : roleKind;
  const label = entryLabel(entry);
  return {
    id: entry.id,
    kind,
    label,
    title: entryTitle(entry.content) || label,
    at: entry.created_at,
  };
}

/** The newest `catch_up_through` an assistant recap has recorded. */
export function lastCatchUp(entries: BriefEntry[]) {
  return entries.reduce(
    (last, e) => Math.max(last, Number(e.meta.catch_up_through) || 0),
    0,
  );
}

const activeStatus = (s: string) => s === "queued" || s === "running";

export function describeWatch(w: BriefWatch): Watching {
  return {
    id: w.id,
    symbol: w.symbol,
    rule: `${w.direction} ${w.percent}%`,
    status: w.status || "Watching",
    stale: /stale|unavailable/i.test(w.status || ""),
  };
}

/**
 * The most recent failed job that nothing has replaced since: a failure the
 * user can retry. Chat failures are retried from their own question.
 */
export function retryableJob(jobs: BriefJob[]) {
  const sorted = [...jobs]
    .filter((j) => j.operation !== "chat")
    .sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? ""));
  const failed = sorted.find((j) => j.status === "failed");
  if (!failed) return undefined;
  const replaced = sorted.some(
    (j) =>
      j.operation === failed.operation &&
      j.status !== "failed" &&
      j.status !== "cancelled" &&
      (j.created_at ?? "") > (failed.created_at ?? ""),
  );
  return replaced ? undefined : failed;
}

export function buildBriefing(input: BriefInput): Briefing {
  const arrived = input.arrived;
  const count = Math.max(input.arrivedCount, arrived.length);
  const arrivals = arrived.slice(-MAX_ARRIVALS).reverse().map(arrivalFor);
  const working = input.jobs
    .filter((j) => activeStatus(j.status) && j.operation !== "paper_poll")
    .map((j) => ({
      id: j.id,
      operation: j.operation,
      message: j.message,
      progress: j.progress,
    }));
  const watching = (input.watches ?? [])
    .filter((w) => w.enabled)
    .map(describeWatch);
  const stale = watching.find((w) => w.stale);
  const failed = retryableJob(input.jobs);

  const suggestions: Suggestion[] = [];
  const add = (s: Suggestion) => suggestions.push(s);
  if (failed)
    add({
      id: "retry-" + failed.id,
      title: "Retry " + failed.operation.replaceAll("_", " "),
      reason: failed.error
        ? "It stopped: " + failed.error
        : "The last run did not finish.",
      action: { kind: "retry", jobId: failed.id },
    });
  if (arrived.length)
    add({
      id: "catch-up",
      title: "Catch me up",
      reason: `${count} ${count === 1 ? "update" : "updates"} since you were last here, summarised with sources.`,
      action: { kind: "catch-up" },
    });
  if (stale)
    add({
      id: "stale-" + stale.id,
      title: "Check the " + stale.symbol + " price feed",
      reason:
        "The watch on " + stale.symbol + " reports: " + stale.status + ".",
      action: { kind: "tool", tool: "watches" },
    });
  if (input.portfolios === 0)
    add({
      id: "create-portfolio",
      title: "Create your first portfolio",
      reason: "A ledger gives your research something real to work from.",
      action: { kind: "tool", tool: "portfolio-create" },
    });
  else if (input.holdings === 0)
    add({
      id: "import-holdings",
      title: "Import your holdings",
      reason: "The active portfolio has no positions recorded yet.",
      action: { kind: "tool", tool: "ledger" },
    });
  if (input.datasets === 0)
    add({
      id: "market-history",
      title: "Add market history",
      reason: "Simulations and signals need saved price history.",
      action: { kind: "tool", tool: "market-fetch" },
    });
  if (input.watches && !watching.length)
    add({
      id: "first-watch",
      title: "Set a market watch",
      reason: "I can post price alerts and a closing brief here.",
      action: { kind: "tool", tool: "watches" },
    });

  const first = input.loaded && input.entries.length === 0;
  let mode: Briefing["mode"] = "quiet";
  let headline = "All quiet.";
  let lead = "Nothing new since you were last here.";
  if (!input.loaded) {
    mode = "loading";
    headline = "Checking what’s new…";
    lead = "";
  } else if (first) {
    mode = "first-run";
    headline = "What are we researching?";
    lead =
      "I keep watch, run the numbers and report back here. Start with one of these, or ask me anything below.";
  } else if (count) {
    mode = "arrived";
    headline = `${count} ${count === 1 ? "update" : "updates"} since you were last here.`;
    lead = summarise(arrived);
    if (count > arrived.length)
      lead += `, and ${count - arrived.length} earlier`;
  } else if (working.length) {
    mode = "working";
    headline = "Working on it.";
    lead = "Nothing new yet. I’ll post the result here when it finishes.";
  }
  if (mode === "quiet" || mode === "working") {
    const watchNote = watching.length
      ? `Watching ${watching.length} ${watching.length === 1 ? "symbol" : "symbols"}.`
      : "";
    lead = [lead, watchNote].filter(Boolean).join(" ");
  }
  return {
    mode,
    headline,
    lead,
    arrivals,
    moreArrivals: Math.max(0, count - arrivals.length),
    working,
    watching,
    suggestions: suggestions.slice(0, MAX_SUGGESTIONS),
  };
}

function summarise(arrived: BriefEntry[]) {
  const totals = new Map<string, number>();
  for (const e of arrived) {
    const label = arrivalFor(e).kind;
    totals.set(label, (totals.get(label) ?? 0) + 1);
  }
  const names: Record<string, [string, string]> = {
    alert: ["price alert", "price alerts"],
    brief: ["brief", "briefs"],
    result: ["finished piece of research", "finished pieces of research"],
    update: ["other update", "other updates"],
  };
  return [...totals]
    .map(([kind, n]) => `${n} ${names[kind][n === 1 ? 0 : 1]}`)
    .join(", ");
}
