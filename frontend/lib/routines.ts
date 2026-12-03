import type { components } from "./api-types";

/**
 * Names and small pure helpers for the marmot's routines. The routine list,
 * their schedules and their last results come from the API; this file only
 * holds what the feed needs before that list has loaded, and how to say
 * errors and results in plain words.
 */
export type RoutineId = components["schemas"]["RoutineInfo"]["id"];
export type Routine = components["schemas"]["RoutineInfo"];
export type RoutineResult = components["schemas"]["RoutineResult"];
export type RoutineRun = components["schemas"]["RoutineRun"];
export type CompanionSettings = components["schemas"]["CompanionSettings"];
export type CompanionSettingsUpdate =
  components["schemas"]["CompanionSettingsUpdate"];
export type Inbox = components["schemas"]["Inbox"];

/** One line for each routine, in place of the longer text the API sends. */
export const routineBlurbs: Record<RoutineId, string> = {
  morning_brief: "Where things stand, each market morning.",
  closing_brief: "Where your watches ended the day.",
  portfolio_check: "When a position grows large or holdings change.",
  cash_flow: "Upcoming payments and projected shortfalls.",
  weekly_review: "Research, watches and holdings, once a week.",
  follow_up: "Nudges about loose ends.",
  research_ideas: "Statistical ideas worth studying.",
};

/** The label an entry carries in the feed, the notice and the briefing. */
export const routineLabels: Record<RoutineId, string> = {
  morning_brief: "Morning brief",
  closing_brief: "Closing brief",
  portfolio_check: "Portfolio check",
  cash_flow: "Cash-flow notice",
  weekly_review: "Weekly review",
  follow_up: "Follow-up",
  research_ideas: "Research ideas",
};

/** The routine an entry came from, when it came from one. */
export function routineOf(meta: Record<string, unknown> | undefined) {
  const id = meta?.routine;
  return typeof id === "string" && id in routineLabels
    ? (id as RoutineId)
    : undefined;
}

export const proactivityLevels = [
  {
    id: "quiet",
    name: "Quiet",
    blurb: "Only when something needs you.",
  },
  {
    id: "balanced",
    name: "Balanced",
    blurb: "Plus briefs and a weekly review.",
  },
  {
    id: "engaged",
    name: "Engaged",
    blurb: "Everything, with follow-ups.",
  },
  {
    id: "custom",
    name: "Custom",
    blurb: "Your own mix.",
  },
] as const;

export const weekdays = [
  "monday",
  "tuesday",
  "wednesday",
  "thursday",
  "friday",
  "saturday",
  "sunday",
] as const;

/**
 * Turns an API error into one sentence. A rejected update arrives either as a
 * plain message or as a JSON list of problems with a field path and a message.
 */
export function problemText(message: string): string {
  let parsed: unknown;
  try {
    parsed = JSON.parse(message);
  } catch {
    return clean(message);
  }
  const list = Array.isArray(parsed) ? parsed : [parsed];
  const lines = list
    .map((item) => {
      if (typeof item === "string") return clean(item);
      if (!item || typeof item !== "object") return "";
      const { msg, loc } = item as { msg?: unknown; loc?: unknown };
      if (typeof msg !== "string") return "";
      const field = Array.isArray(loc)
        ? loc
            .filter((p) => typeof p === "string" && p !== "body")
            .join(" › ")
            .replaceAll("_", " ")
            .replace(/^timezone/, "time zone")
            .replace(/^./, (c) => c.toUpperCase())
        : "";
      return (field ? field + ": " : "") + clean(msg);
    })
    .filter(Boolean);
  return lines.length ? lines.join(" ") : clean(message);
}

function clean(text: string) {
  const line = text.replace(/^Value error,\s*/i, "").trim();
  return line && !/[.!?]$/.test(line) ? line + "." : line;
}

/** The outcome of a run in a word, so it never depends on colour. */
export const statusWord: Record<RoutineResult["status"], string> = {
  posted: "Posted",
  nothing_to_report: "Nothing to report",
  could_not_run: "Could not run",
};
