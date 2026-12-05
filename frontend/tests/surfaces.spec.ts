import { expect, test } from "@playwright/test";
import { tools } from "../lib/research-tools";
import {
  addressFor,
  parseAddress,
  sameAddress,
  surfaces,
} from "../lib/surfaces";

test("each surface has its own address and reads back from it", () => {
  for (const s of surfaces) {
    expect(addressFor(s.id)).toBe("#" + s.id);
    expect(parseAddress(addressFor(s.id))).toEqual({
      surface: s.id,
      tool: null,
    });
  }
  expect(surfaces.map((s) => s.id)).toEqual([
    "today",
    "bot",
    "portfolio",
    "tools",
    "settings",
  ]);
});

test("#assistant and an empty address both open Today", () => {
  expect(parseAddress("#assistant")).toEqual({ surface: "today", tool: null });
  expect(parseAddress("")).toEqual({ surface: "today", tool: null });
  expect(parseAddress("#")).toEqual({ surface: "today", tool: null });
  expect(sameAddress("#assistant", "#today")).toBe(true);
  expect(sameAddress("#assistant", "#tools")).toBe(false);
});

test("every tool except the catch-up action has an address", () => {
  const pages = tools.filter((t) => t.id !== "catch-up");
  expect(pages.length).toBe(tools.length - 1);
  for (const t of pages) {
    const hash = addressFor("tools", t.id);
    expect(hash).toBe("#tools/" + t.id);
    expect(parseAddress(hash)).toEqual({ surface: "tools", tool: t.id });
  }
  // Catch-up sends a request, so it is never an address.
  expect(parseAddress("#tools/catch-up")).toEqual({
    surface: "tools",
    tool: null,
  });
});

test("unknown addresses fall back safely", () => {
  expect(parseAddress("#nowhere")).toEqual({ surface: "today", tool: null });
  expect(parseAddress("#tools/not-a-tool")).toEqual({
    surface: "tools",
    tool: null,
  });
  expect(parseAddress("#tools/backtest/extra")).toEqual({
    surface: "tools",
    tool: "backtest",
  });
});
