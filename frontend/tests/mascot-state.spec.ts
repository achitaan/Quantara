import { expect, test } from "@playwright/test";
import {
  easeGaze,
  FACING_YAW,
  gazeAngles,
  gazeDistance,
  gazeLimits,
  noGaze,
} from "../lib/gaze";
import { marmotLine } from "../lib/marmot-lines";
import {
  mascotPriority,
  mascotTimings,
  nextMascotChange,
  resolveMascot,
  touchReactions,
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
  touchedAt: null,
  touchKind: "wave",
  sentAt: null,
};
const reasonOf = (s: Partial<MascotSignals>) =>
  resolveMascot({ ...quiet, ...s }).reason;

// What makes each rule apply, so priority can be tested exhaustively.
const conditions: Record<MascotReason, Partial<MascotSignals>> = {
  touched: { touchedAt: now - 500 },
  listening: { typingAt: now - 1_000 },
  acknowledged: { sentAt: now - 400 },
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
    touched: "Wave",
    listening: "Listening",
    acknowledged: "Nod",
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
    "touched",
    "listening",
    "acknowledged",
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
  // A touch changes the pose only; its words are those of the state beneath.
  const statuses = mascotPriority
    .filter((reason) => reason !== "touched")
    .map((reason) => resolveMascot({ ...quiet, ...conditions[reason] }).status);
  expect(statuses.every((s) => s.trim().length > 0)).toBe(true);
  expect(new Set(statuses).size).toBe(statuses.length);
  expect(
    resolveMascot({ ...quiet, working: true, workingLabel: "Reviewing" })
      .status,
  ).toContain("Reviewing");
  // The badge carries the count; the words do not repeat it.
  expect(resolveMascot({ ...quiet, unseen: 3 }).status).toBe("New on Today");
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

test("a touch gestures, then lets the state beneath show again", () => {
  const touched = (ms: number) => ({ touchedAt: now - ms });
  expect(reasonOf(touched(mascotTimings.touchMs - 1))).toBe("touched");
  expect(reasonOf(touched(mascotTimings.touchMs))).toBe("ready");
  // It outranks even typing and live work, because the person just did it...
  expect(
    reasonOf({ ...touched(100), typingAt: now - 100, working: true }),
  ).toBe("touched");
  // ...but says nothing different: the status still describes the work.
  const during = resolveMascot({
    ...quiet,
    ...touched(100),
    working: true,
    workingLabel: "Reviewing",
  });
  expect(during.pose).toBe("Wave");
  expect(during.status).toBe("Working · Reviewing");
  // The two gestures take turns, so it is not the same every time.
  expect(
    resolveMascot({ ...quiet, ...touched(100), touchKind: "ear-flick" }).pose,
  ).toBe("EarFlick");
  expect(touchReactions).toEqual(["wave", "ear-flick"]);
});

test("a sent message earns a nod before the work begins", () => {
  expect(reasonOf({ sentAt: now - 100, working: true })).toBe("acknowledged");
  expect(reasonOf({ sentAt: now - mascotTimings.sentMs, working: true })).toBe(
    "research",
  );
  // Typing the next message wins over the nod.
  expect(reasonOf({ sentAt: now - 100, typingAt: now - 50 })).toBe("listening");
  expect(resolveMascot({ ...quiet, sentAt: now - 100 }).status).toMatch(
    /sent/i,
  );
});

test("the head follows the pointer when idle, the message box while typing, and nothing while working", () => {
  const gazeOf = (s: Partial<MascotSignals>) =>
    resolveMascot({ ...quiet, ...s }).gaze;
  expect(gazeOf({})).toBe("pointer");
  expect(gazeOf({ typingAt: now - 500 })).toBe("composer");
  expect(gazeOf({ working: true })).toBe("none");
  expect(gazeOf({ sentAt: now - 100 })).toBe("none");
  expect(gazeOf({ lastActivity: now - mascotTimings.restingMs })).toBe("none");
  expect(gazeOf({ unseen: 1 })).toBe("pointer");
  expect(gazeOf({ touchedAt: now - 100 })).toBe("pointer");
  // Every reason has an answer, so no rule can forget the gaze.
  for (const reason of mascotPriority)
    expect(["pointer", "composer", "none"]).toContain(
      resolveMascot({ ...quiet, ...conditions[reason] }).gaze,
    );
});

test("touch and nod windows are scheduled like the others", () => {
  const wait = nextMascotChange({ ...quiet, touchedAt: now - 1_000 });
  expect(wait).toBeGreaterThan(mascotTimings.touchMs - 1_000);
  expect(wait).toBeLessThan(mascotTimings.touchMs - 1_000 + 100);
  const nod = nextMascotChange({ ...quiet, sentAt: now - 300 });
  expect(nod).toBeGreaterThan(mascotTimings.sentMs - 300);
});

test("the marmot's lines come from its state and vary from touch to touch", () => {
  const base = { unseen: 0, working: false, resting: false, watching: null };
  const first = marmotLine({ ...base, count: 1 });
  const second = marmotLine({ ...base, count: 2 });
  expect(first).not.toBe(second);
  expect(marmotLine({ ...base, unseen: 2, count: 1 })).toContain(
    "2 new things",
  );
  expect(marmotLine({ ...base, unseen: 1, count: 1 })).toContain(
    "one new thing",
  );
  expect(marmotLine({ ...base, working: true, count: 1 })).toMatch(/working/i);
  expect(marmotLine({ ...base, resting: true, count: 1 })).toMatch(/resting/i);
  expect(marmotLine({ ...base, watching: 2, count: 3 })).toContain("2 symbols");
  // It never states a figure of its own.
  for (let n = 1; n < 9; n++)
    expect(marmotLine({ ...base, count: n })).not.toMatch(/\d+(\.\d+)?%/);
});

test("the head's turn stays inside a small range, however far the pointer is", () => {
  const from = { x: 700, y: 200 };
  const extremes = [
    { x: -5000, y: -5000 },
    { x: 5000, y: 5000 },
    { x: -5000, y: 5000 },
    { x: 5000, y: -5000 },
    from,
  ].map((to) => gazeAngles(from, to));
  for (const g of extremes) {
    expect(Math.abs(g.yaw - FACING_YAW)).toBeLessThanOrEqual(
      gazeLimits.yaw + 1e-9,
    );
    expect(Math.abs(g.pitch)).toBeLessThanOrEqual(gazeLimits.pitch + 0.1);
    expect(Math.abs(g.roll)).toBeLessThanOrEqual(gazeLimits.roll + 1e-9);
  }
  // Right of the marmot turns right; left turns left; above looks up.
  expect(gazeAngles(from, { x: 1400, y: 200 }).yaw).toBeGreaterThan(
    gazeAngles(from, { x: 0, y: 200 }).yaw,
  );
  expect(gazeAngles(from, { x: 700, y: 0 }).pitch).toBeLessThan(
    gazeAngles(from, { x: 700, y: 900 }).pitch,
  );
});

test("the gaze is eased: it moves toward the target without jumping or overshooting", () => {
  const target = gazeAngles({ x: 0, y: 0 }, { x: 900, y: 0 });
  let g = noGaze;
  const steps: number[] = [];
  for (let i = 0; i < 30; i++) {
    g = easeGaze(g, target, 1 / 30);
    steps.push(g.yaw);
  }
  expect(steps[0]).toBeLessThan(target.yaw * 0.3);
  for (let i = 1; i < steps.length; i++) {
    expect(steps[i]).toBeGreaterThanOrEqual(steps[i - 1]);
    expect(steps[i]).toBeLessThanOrEqual(target.yaw + 1e-9);
  }
  expect(gazeDistance(g, target)).toBeLessThan(0.05);
  // Returning to centre is eased the same way.
  const back = easeGaze(target, noGaze, 1 / 30);
  expect(back.yaw).toBeLessThan(target.yaw);
  expect(back.yaw).toBeGreaterThan(0);
});
