import type { Pose } from "../components/marmot";

/**
 * Which pose the marmot takes, and the words that go with it. A pose is never
 * the only carrier of information: every result has a status line.
 *
 * Priority, highest first. The first rule that applies wins:
 *
 *   1. Listening  the user has typed in the ask bar within the last 8 seconds
 *   2. Research   a job is queued or running
 *   3. Presenting a reply or result arrived within the last 8 seconds
 *   4. Alert      something proactive arrived that has not been seen yet
 *   5. Welcome    the first 6 seconds after the workspace opened
 *   6. Resting    no interaction for 90 seconds
 *   7. Ready      everything else
 *
 * Listening ranks first because the person is acting right now; Research
 * outranks the two "something arrived" poses because live work is more
 * current than news; Alert sits below Presenting so a fresh reply is shown
 * once before the standing alert returns.
 */
export const mascotPriority = [
  "listening",
  "research",
  "presenting",
  "alert",
  "welcome",
  "resting",
  "ready",
] as const;
export type MascotReason = (typeof mascotPriority)[number];

export const mascotTimings = {
  typingMs: 8_000,
  presentingMs: 8_000,
  welcomeMs: 6_000,
  restingMs: 90_000,
} as const;

export interface MascotSignals {
  /** Current time, in milliseconds. */
  now: number;
  /** When the workspace opened. */
  sessionStart: number;
  /** Last click, key press or pointer move. */
  lastActivity: number;
  /** Last keystroke in the ask bar while it held text; null when it is empty. */
  typingAt: number | null;
  /** A job is queued or running. */
  working: boolean;
  /** What the running job says it is doing, if anything. */
  workingLabel?: string;
  /** When a reply or result last arrived; null if none this session. */
  arrivedAt: number | null;
  /** How many proactive updates the user has not seen. */
  unseen: number;
}

export interface MascotState {
  pose: Pose;
  reason: MascotReason;
  status: string;
}

const plural = (n: number, one: string, many: string) =>
  n + " " + (n === 1 ? one : many);

export function resolveMascot(s: MascotSignals): MascotState {
  if (s.typingAt !== null && s.now - s.typingAt < mascotTimings.typingMs)
    return { pose: "Listening", reason: "listening", status: "Listening…" };
  if (s.working)
    return {
      pose: "Research",
      reason: "research",
      status: s.workingLabel ? "Working · " + s.workingLabel : "Working on it",
    };
  if (s.arrivedAt !== null && s.now - s.arrivedAt < mascotTimings.presentingMs)
    return {
      pose: "Presenting",
      reason: "presenting",
      status: "Something just came in",
    };
  if (s.unseen > 0)
    return {
      pose: "Alert",
      reason: "alert",
      status: plural(s.unseen, "new update", "new updates") + " for you",
    };
  if (s.now - s.sessionStart < mascotTimings.welcomeMs)
    return {
      pose: "Welcome",
      reason: "welcome",
      status: "Hello. I’m keeping watch.",
    };
  if (s.now - s.lastActivity >= mascotTimings.restingMs)
    return {
      pose: "Resting",
      reason: "resting",
      status: "Resting. Nothing needs you.",
    };
  return { pose: "Ready", reason: "ready", status: "Ready when you are" };
}

/**
 * Milliseconds until the pose could change on its own because a time window
 * ends, or null when only an event can change it.
 */
export function nextMascotChange(s: MascotSignals): number | null {
  const waits: number[] = [];
  if (s.typingAt !== null)
    waits.push(s.typingAt + mascotTimings.typingMs - s.now);
  if (s.arrivedAt !== null)
    waits.push(s.arrivedAt + mascotTimings.presentingMs - s.now);
  waits.push(s.sessionStart + mascotTimings.welcomeMs - s.now);
  waits.push(s.lastActivity + mascotTimings.restingMs - s.now);
  const upcoming = waits.filter((ms) => ms > 0);
  return upcoming.length ? Math.min(...upcoming) + 25 : null;
}
