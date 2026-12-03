/**
 * Builds the readable "how this was worked out" trail from what the backend
 * records. Nothing here invents text: every part is copied from a recorded
 * field, and a part that was not recorded is left out.
 *
 * The model's own reasoning is a separate part. It is shown only when the
 * backend supplied it (`meta.reasoning` on a finished reply, `details.reasoning`
 * on a running job). The recorded steps are a log of what was done, never
 * labelled as the model's thoughts.
 */

import { safeHref } from "./links";

type Bag = Record<string, unknown>;
const bag = (v: unknown): Bag =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Bag) : {};
const list = (v: unknown): Bag[] =>
  Array.isArray(v) ? v.filter((x) => x && typeof x === "object") : [];
const str = (v: unknown) => (typeof v === "string" ? v : "");
const words = (v: unknown) => str(v).replaceAll("_", " ");

export interface TrailStep {
  role: string;
  activity: string;
}
export interface TrailTool {
  name: string;
  /** A short "key value" summary of the arguments, when recorded. */
  inputs: string;
  reportId?: string;
  error?: string;
}
export interface TrailPassage {
  name: string;
  page: string;
  text: string;
}
export interface TrailWebSource {
  title: string;
  href?: string;
  server: string;
  snippet: string;
}
export interface Trail {
  reasoning?: string;
  steps: TrailStep[];
  tools: TrailTool[];
  passages: TrailPassage[];
  /** Outside sources an MCP server or public data source returned. */
  web: TrailWebSource[];
  retrieval?: { mode: string; passages: number };
  seconds?: number;
  warning?: string;
  deep?: boolean;
}

/** Reasoning text, or undefined when absent, empty or not a string. */
export function reasoningText(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value : undefined;
}

function argumentSummary(args: unknown) {
  return Object.entries(bag(args))
    .filter(([, v]) => ["string", "number", "boolean"].includes(typeof v))
    .slice(0, 4)
    .map(([k, v]) => k.replaceAll("_", " ") + " " + String(v))
    .join(" · ");
}

/** The trail for a finished entry, from its recorded `meta`. */
export function finishedTrail(meta: unknown): Trail {
  const m = bag(meta);
  return {
    reasoning: reasoningText(m.reasoning),
    steps: list(m.steps).map((s) => ({
      role: str(s.role) || "Step",
      activity: str(s.activity),
    })),
    tools: list(m.tools).map((t) => ({
      name: str(t.name) || "Tool",
      inputs: argumentSummary(t.arguments),
      reportId: typeof t.report_id === "string" ? t.report_id : undefined,
      error: typeof t.error === "string" ? t.error : undefined,
    })),
    passages: list(m.sources).map((s) => ({
      name: str(s.name) || "Document",
      page: String(s.page ?? ""),
      text: str(s.text),
    })),
    web: list(m.web_sources).map((w) => ({
      title: str(w.title),
      href: safeHref(w.url),
      server: str(w.server),
      snippet: str(w.snippet),
    })),
    deep: m.deep_research === true,
    retrieval:
      typeof m.retrieval_mode === "string"
        ? {
            mode: words(m.retrieval_mode),
            passages: list(m.sources).length,
          }
        : undefined,
    seconds:
      typeof m.latency_seconds === "number" ? m.latency_seconds : undefined,
    warning: str(m.warning) || undefined,
  };
}

export function hasTrail(t: Trail) {
  return Boolean(
    t.reasoning ||
      t.steps.length ||
      t.tools.length ||
      t.passages.length ||
      t.web.length ||
      t.retrieval ||
      t.warning,
  );
}

/** One line for the collapsed trail, such as "3 steps · 2 tools · 4 passages · 2.1s". */
export function trailSummary(t: Trail) {
  const count = (n: number, one: string, many = one + "s") =>
    n ? [n + " " + (n === 1 ? one : many)] : [];
  return [
    ...(t.reasoning ? ["model reasoning"] : []),
    ...count(t.steps.length, "step"),
    ...count(t.tools.length, "tool"),
    ...count(t.passages.length, "passage"),
    ...count(t.web.length, "web source"),
    ...(t.seconds !== undefined ? [t.seconds.toFixed(1) + "s"] : []),
    ...(t.warning ? ["1 warning"] : []),
  ].join(" · ");
}

export interface LiveTrail {
  /** Recorded steps so far, oldest first. */
  steps: TrailStep[];
  /** What the job is doing right now, from its phase. */
  current: string;
  reasoning?: string;
  draft?: string;
  /** "local embeddings · 3 passages" once retrieval has run. */
  retrieval?: string;
}

const phaseLabels: Record<string, string> = {
  generating: "Writing the reply",
  validating: "Checking the reply against recorded sources",
};

/** The trail for a running job, from its `details` and progress message. */
export function liveTrail(details: unknown, message: string): LiveTrail {
  const d = bag(details);
  const phase = str(d.phase);
  const tool = str(d.tool);
  const sources =
    typeof d.source_count === "number" ? d.source_count : undefined;
  const mode = words(d.retrieval_mode);
  return {
    steps: list(d.steps).map((s) => ({
      role: str(s.role) || "Step",
      activity: str(s.activity),
    })),
    current:
      phase === "tool" && tool
        ? "Running " + words(tool)
        : phaseLabels[phase] || message || "Working",
    reasoning: reasoningText(d.reasoning),
    draft: str(d.draft) || undefined,
    retrieval:
      mode || sources !== undefined
        ? [mode, sources !== undefined ? sources + " passages" : ""]
            .filter(Boolean)
            .join(" · ")
        : undefined,
  };
}
