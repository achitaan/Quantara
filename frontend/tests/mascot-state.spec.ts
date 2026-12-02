import { expect, test } from "@playwright/test";
import {
  mascotPriority,
  mascotTimings,
  nextMascotChange,
  resolveMascot,
  type MascotReason,
  type MascotSignals,
} from "../lib/mascot-state";

const start = 1_000_000;
const now = start + 600_000;
// A quiet moment: the session is old, the user was active a moment ago.
const quiet: MascotSignals = {
  now,
  sessionStart: start,
  lastActivity: now - 2_000,
  typingAt: null,
  working: false,
  arrivedAt: null,
  unseen: 0,
};
const reasonOf = (s: Partial<MascotSignals>) =>
  resolveMascot({ ...quiet, ...s }).reason;

// What makes each rule apply, so priority can be tested exhaustively.
const conditions: Record<MascotReason, Partial<MascotSignals>> = {
  listening: { typingAt: now - 1_000 },
  research: { working: true, workingLabel: "Reviewing the evidence" },
  presenting: { arrivedAt: now - 1_000 },
  alert: { unseen: 2 },
  welcome: { sessionStart: now - 1_000 },
  resting: { lastActivity: now - mascotTimings.restingMs - 1 },
  ready: {},
};

test("the marmot rests at Ready when nothing is happening", () => {
  const state = resolveMascot(quiet);
  expect(state.pose).toBe("Ready");
  expect(state.reason).toBe("ready");
});

test("each situation maps to the documented pose", () => {
  const poses = Object.fromEntries(
    mascotPriority.map((reason) => [
      reason,
      resolveMascot({ ...quiet, ...conditions[reason] }).pose,
    ]),
  );
  expect(poses).toEqual({
    listening: "Listening",
    research: "Research",
    presenting: "Presenting",
    alert: "Alert",
    welcome: "Welcome",
    resting: "Resting",
    ready: "Ready",
  });
});

test("the priority order is the written order, rule by rule", () => {
  // With every rule from position i onward switched on, rule i must win.
  mascotPriority.forEach((reason, i) => {
    const active = mascotPriority
      .slice(i)
      .reduce((all, r) => ({ ...all, ...conditions[r] }), {});
    expect(reasonOf(active), `from ${reason}`).toBe(reason);
  });
  expect(mascotPriority).toEqual([
    "listening",
    "research",
    "presenting",
    "alert",
    "welcome",
    "resting",
    "ready",
  ]);
});

test("typing wins over a running job, and a running job over news", () => {
  expect(reasonOf({ typingAt: now - 500, working: true, unseen: 3 })).toBe(
    "listening",
  );
  expect(reasonOf({ working: true, unseen: 3, arrivedAt: now - 500 })).toBe(
    "research",
  );
  expect(reasonOf({ unseen: 3, arrivedAt: now - 500 })).toBe("presenting");
});

test("timed poses end on schedule and fall back to the next rule", () => {
  const typing = { typingAt: now - mascotTimings.typingMs + 100 };
  expect(reasonOf(typing)).toBe("listening");
  expect(reasonOf({ typingAt: now - mascotTimings.typingMs - 1 })).toBe(
    "ready",
  );
  expect(reasonOf({ arrivedAt: now - mascotTimings.presentingMs - 1 })).toBe(
    "ready",
  );
  // After Presenting ends, an unseen update shows as Alert.
  expect(
    reasonOf({ arrivedAt: now - mascotTimings.presentingMs - 1, unseen: 1 }),
  ).toBe("alert");
  // Welcome only covers the first moments of the session.
  expect(reasonOf({ sessionStart: now - mascotTimings.welcomeMs + 100 })).toBe(
    "welcome",
  );
  expect(reasonOf({ sessionStart: now - mascotTimings.welcomeMs - 1 })).toBe(
    "ready",
  );
  expect(reasonOf({ lastActivity: now - mascotTimings.restingMs })).toBe(
    "resting",
  );
});

test("every state has words, because a pose alone says nothing", () => {
  const statuses = mascotPriority.map(
    (reason) => resolveMascot({ ...quiet, ...conditions[reason] }).status,
  );
  expect(statuses.every((s) => s.trim().length > 0)).toBe(true);
  expect(new Set(statuses).size).toBe(statuses.length);
  expect(
    resolveMascot({ ...quiet, working: true, workingLabel: "Reviewing" })
      .status,
  ).toContain("Reviewing");
  expect(resolveMascot({ ...quiet, unseen: 1 }).status).toBe(
    "1 new update for you",
  );
  expect(resolveMascot({ ...quiet, unseen: 3 }).status).toBe(
    "3 new updates for you",
  );
});

test("the next timed change is reported so the pose can update itself", () => {
  const wait = nextMascotChange({
    ...quiet,
    typingAt: now - mascotTimings.typingMs + 3_000,
  });
  expect(wait).toBeGreaterThan(3_000);
  expect(wait).toBeLessThan(3_200);
  // Nothing pending once every window has passed and the session is idle.
  expect(
    nextMascotChange({
      ...quiet,
      lastActivity: now - mascotTimings.restingMs - 5,
    }),
  ).toBeNull();
});
