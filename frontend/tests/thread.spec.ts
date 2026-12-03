import { expect, test } from "@playwright/test";
import {
  buildThread,
  dayLabel,
  GROUP_GAP_MS,
  sideOf,
  STAMP_GAP_MS,
  type ThreadEntry,
  type ThreadItem,
} from "../lib/thread";

const NOW = new Date(2026, 11, 2, 15, 0, 0).getTime();
const at = (daysAgo: number, hour: number, minute = 0) =>
  new Date(2026, 11, 2 - daysAgo, hour, minute, 0).toISOString();
const e = (
  id: number,
  role: string,
  created_at?: string,
  meta: Record<string, unknown> = {},
  key = role + id,
): ThreadEntry => ({ id, key, role, meta, created_at });

const shape = (items: ThreadItem<ThreadEntry>[]) =>
  items.map((i) =>
    i.kind === "stamp"
      ? ["stamp", i.newDay ? "day" : "gap"]
      : [i.id, i.side, i.position, i.avatar],
  );

test("what you write is yours; everything else is the marmot's", () => {
  expect(sideOf({ role: "user" })).toBe("you");
  for (const role of ["assistant", "watch", "brief", "action"])
    expect(sideOf({ role }), role).toBe("marmot");
  const thread = buildThread(
    ["user", "assistant", "watch", "brief", "action"].map((role, i) =>
      e(i + 1, role),
    ),
  );
  expect(thread.map((t) => (t.kind === "message" ? t.side : "stamp"))).toEqual([
    "you",
    "marmot",
    "marmot",
    "marmot",
    "marmot",
  ]);
});

test("the thread reads oldest first, whatever order the entries arrive in", () => {
  const thread = buildThread([e(3, "assistant"), e(1, "user"), e(2, "watch")]);
  expect(thread.map((t) => (t.kind === "message" ? t.id : 0))).toEqual([
    1, 2, 3,
  ]);
});

test("a run from one sender is a group: one avatar, joined corners", () => {
  const thread = buildThread([
    e(1, "user", at(0, 9, 0)),
    e(2, "assistant", at(0, 9, 1)),
    e(3, "watch", at(0, 9, 2)),
    e(4, "brief", at(0, 9, 3)),
    e(5, "user", at(0, 9, 4)),
  ]);
  const messages = thread.filter((t) => t.kind === "message");
  expect(shape(messages)).toEqual([
    [1, "you", "single", false],
    [2, "marmot", "first", true],
    [3, "marmot", "middle", false],
    [4, "marmot", "last", false],
    [5, "you", "single", false],
  ]);
});

test("a long pause ends a group even from the same sender", () => {
  const thread = buildThread([
    e(1, "assistant", at(0, 9, 0)),
    e(2, "assistant", at(0, 9, 5)),
    e(
      3,
      "assistant",
      new Date(
        new Date(at(0, 9, 5)).getTime() + GROUP_GAP_MS + 60_000,
      ).toISOString(),
    ),
  ]);
  expect(shape(thread.filter((t) => t.kind === "message"))).toEqual([
    [1, "marmot", "first", true],
    [2, "marmot", "last", false],
    [3, "marmot", "single", true],
  ]);
});

test("a new day and a long silence get a quiet stamp; ordinary neighbours do not", () => {
  const thread = buildThread([
    e(1, "user", at(1, 22, 0)),
    e(2, "assistant", at(1, 22, 1)),
    e(3, "brief", at(0, 8, 0)),
    e(4, "user", at(0, 8, 2)),
    e(5, "assistant", at(0, 8, 3)),
    e(
      6,
      "watch",
      new Date(new Date(at(0, 8, 3)).getTime() + STAMP_GAP_MS).toISOString(),
    ),
  ]);
  expect(thread.filter((t) => t.kind === "stamp")).toHaveLength(3);
  expect(
    thread.map((t) => (t.kind === "stamp" ? (t.newDay ? "DAY" : "gap") : t.id)),
  ).toEqual(["DAY", 1, 2, "DAY", 3, 4, 5, "gap", 6]);
  // Not every bubble is stamped.
  expect(thread.filter((t) => t.kind === "message")).toHaveLength(6);
});

test("days are named plainly: today, yesterday, a weekday, then a date", () => {
  expect(dayLabel(at(0, 3), NOW)).toBe("Today");
  expect(dayLabel(at(1, 23), NOW)).toBe("Yesterday");
  expect(dayLabel(at(3, 10), NOW)).toBe(
    new Date(at(3, 10)).toLocaleDateString(undefined, { weekday: "long" }),
  );
  const older = dayLabel(at(20, 10), NOW);
  expect(older).toMatch(/\d/);
  expect(older).not.toMatch(/Today|Yesterday/);
  expect(dayLabel(new Date(2025, 5, 3, 10).toISOString(), NOW)).toContain(
    "2025",
  );
});

test("entries without a time still sit in the thread, with no stamp", () => {
  const thread = buildThread([e(1, "user"), e(2, "assistant")]);
  expect(thread.every((t) => t.kind === "message")).toBe(true);
});

test("an answer knows its question when other messages came between them", () => {
  const thread = buildThread([
    e(1, "user", undefined, {}, "ask:a"),
    e(2, "action"),
    e(3, "assistant", undefined, { reply_to: "ask:a" }, "reply:a"),
    e(4, "user", undefined, {}, "ask:b"),
    e(5, "assistant", undefined, { reply_to: "ask:b" }, "reply:b"),
  ]);
  const byId = new Map(
    thread.flatMap((t) => (t.kind === "message" ? [[t.id, t] as const] : [])),
  );
  expect(byId.get(3)?.question?.id).toBe(1);
  // An answer straight after its question needs no quote.
  expect(byId.get(5)?.question).toBeUndefined();
});

test("an answer whose question is not loaded stands alone, without a quote", () => {
  const thread = buildThread([
    e(5, "assistant", undefined, { reply_to: "ask:missing" }),
  ]);
  expect(thread).toHaveLength(1);
  expect(thread[0].kind === "message" && thread[0].question).toBeUndefined();
});
