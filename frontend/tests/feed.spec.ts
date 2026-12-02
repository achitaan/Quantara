import { expect, test } from "@playwright/test";
import { buildFeed, type FeedEntry } from "../lib/feed";

const e = (
  id: number,
  role: string,
  key = role + id,
  meta: Record<string, unknown> = {},
): FeedEntry => ({ id, key, role, meta });

test("the feed is newest first, with a question and its answer together", () => {
  const feed = buildFeed([
    e(1, "user", "ask:a"),
    e(2, "assistant", "reply:a", { reply_to: "ask:a" }),
    e(3, "watch"),
    e(4, "user", "ask:b"),
  ]);
  expect(
    feed.map((f) =>
      f.kind === "exchange"
        ? ["exchange", f.question.id, f.answer?.id ?? null]
        : ["entry", f.entry.id],
    ),
  ).toEqual([
    ["exchange", 4, null],
    ["entry", 3],
    ["exchange", 1, 2],
  ]);
});

test("an answer pairs through reply_to even when other entries come between", () => {
  const feed = buildFeed([
    e(1, "user", "ask:a"),
    e(2, "action"),
    e(3, "assistant", "reply:a", { reply_to: "ask:a" }),
  ]);
  expect(feed.map((f) => f.id)).toEqual([3, 2]);
  const exchange = feed.find((f) => f.kind === "exchange");
  expect(exchange?.kind === "exchange" && exchange.answer?.id).toBe(3);
});

test("older answers without reply_to pair with the question just before them", () => {
  const feed = buildFeed([e(1, "user", "ask"), e(2, "assistant", "reply")]);
  expect(feed).toHaveLength(1);
  expect(feed[0].kind).toBe("exchange");
});

test("an answer whose question is not loaded stands alone", () => {
  const feed = buildFeed([
    e(5, "assistant", "reply:z", { reply_to: "ask:missing" }),
  ]);
  expect(feed.map((f) => f.kind)).toEqual(["entry"]);
});
