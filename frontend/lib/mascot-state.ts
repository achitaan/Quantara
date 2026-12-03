import type { Pose } from "../components/marmot";
import type { GazeTarget } from "./gaze";

/**
 * Which pose the marmot takes, where its head points, and the words that go
 * with it. This is the only place that decides them. A pose is never the only
 * carrier of information: every state has a status line.
 *
 * Priority, highest first. The first rule that applies wins:
 *
 *   1. Touched      the person clicked or tapped the marmot within the last 1.9 s
 *   2. Listening    the user has typed in the message box within the last 8 seconds
 *   3. Acknowledged a message was accepted within the last 1.3 s (a nod)
 *   4. Research     a job is queued or running
 *   5. Presenting   a reply or result arrived within the last 8 seconds
 *   6. Alert        something proactive arrived that has not been seen yet
 *   7. Welcome      the first 6 seconds after the workspace opened
 *   8. Resting      no interaction for 90 seconds
 *   9. Ready        everything else
 *
 * Touched is first because it answers something the person just did to the
 * marmot itself, and it lasts only as long as one gesture. It changes the
 * pose and nothing else: the status line keeps describing the state beneath
 * it, so a wave never hides "Working on it". Listening and Acknowledged come
 * next because the person is acting right now; the nod is short enough that
 * the work it starts follows straight away. Research outranks the two
 * "something arrived" poses because live work is more current than news;
 * Alert sits below Presenting so a fresh reply is shown once before the
 * standing alert returns.
 *
 * Gaze follows the pose. The head follows the pointer when the marmot is
 * idle, ready, presenting, alerting or waving; it looks at the message box
 * while the person types; and it stays on its own work (reading, nodding,
 * resting) otherwise.
 */
export const mascotPriority = [
  "touched",
  "listening",
  "acknowledged",
  "research",
  "presenting",
  "alert",
  "welcome",
  "resting",
  "ready",
] as const;
export type MascotReason = (typeof mascotPriority)[number];

/** The two gestures a touch can produce, taken in turn so they vary. */
export const touchReactions = ["wave", "ear-flick"] as const;
export type TouchReaction = (typeof touchReactions)[number];
const reactionPose: Record<TouchReaction, Pose> = {
  wave: "Wave",
  "ear-flick": "EarFlick",
};

export const mascotTimings = {
  typingMs: 8_000,
  presentingMs: 8_000,
  welcomeMs: 6_000,
  restingMs: 90_000,
  /** One touch gesture; a second touch during it does not start another. */
  touchMs: 1_900,
  /** The nod after a message is accepted. */
  sentMs: 1_300,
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
  /** When the marmot was last touched; null if it has not been. */
  touchedAt: number | null;
  /** Which gesture that touch produced. */
  touchKind: TouchReaction;
  /** When a message was last accepted for sending; null if none this session. */
  sentAt: number | null;
}

export interface MascotState {
  pose: Pose;
  reason: MascotReason;
  status: string;
  gaze: GazeTarget;
}

const plural = (n: number, one: string, many: string) =>
  n + " " + (n === 1 ? one : many);

const gazeFor: Record<MascotReason, GazeTarget> = {
  touched: "pointer",
  listening: "composer",
  acknowledged: "none",
  research: "none",
  presenting: "pointer",
  alert: "pointer",
  welcome: "pointer",
  resting: "none",
  ready: "pointer",
};

function underneath(s: MascotSignals): Omit<MascotState, "gaze"> {
  if (s.typingAt !== null && s.now - s.typingAt < mascotTimings.typingMs)
    return { pose: "Listening", reason: "listening", status: "Listening…" };
  if (s.sentAt !== null && s.now - s.sentAt < mascotTimings.sentMs)
    return {
      pose: "Nod",
      reason: "acknowledged",
      status: "Message sent",
    };
  if (s.working)
    return {
      pose: "Research",
      reason: "research",
      status: s.workingLabel ? "Working · " + s.workingLabel : "Working",
    };
  if (s.arrivedAt !== null && s.now - s.arrivedAt < mascotTimings.presentingMs)
    return {
      pose: "Presenting",
      reason: "presenting",
      status: "New reply",
    };
  if (s.unseen > 0)
    return {
      pose: "Alert",
      reason: "alert",
      status: "New on Today",
    };
  if (s.now - s.sessionStart < mascotTimings.welcomeMs)
    return {
      pose: "Welcome",
      reason: "welcome",
      status: "Hello",
    };
  if (s.now - s.lastActivity >= mascotTimings.restingMs)
    return {
      pose: "Resting",
      reason: "resting",
      status: "Resting",
    };
  return { pose: "Ready", reason: "ready", status: "Ready" };
}

export function resolveMascot(s: MascotSignals): MascotState {
  const base = underneath(s);
  if (s.touchedAt !== null && s.now - s.touchedAt < mascotTimings.touchMs)
    return {
      pose: reactionPose[s.touchKind],
      reason: "touched",
      status: base.status,
      gaze: gazeFor.touched,
    };
  return { ...base, gaze: gazeFor[base.reason] };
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
  if (s.touchedAt !== null)
    waits.push(s.touchedAt + mascotTimings.touchMs - s.now);
  if (s.sentAt !== null) waits.push(s.sentAt + mascotTimings.sentMs - s.now);
  waits.push(s.sessionStart + mascotTimings.welcomeMs - s.now);
  waits.push(s.lastActivity + mascotTimings.restingMs - s.now);
  const upcoming = waits.filter((ms) => ms > 0);
  return upcoming.length ? Math.min(...upcoming) + 25 : null;
}
