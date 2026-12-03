/**
 * Where the marmot's head points when it looks at something on screen (the
 * pointer, or the message box while you type). Pure maths, so the limits can
 * be tested without a browser.
 *
 * Angles are the extra head rotation, in radians, added on top of whatever the
 * current animation clip already does. The camera sits to the right of the
 * model, so "looking at the viewer" is already a small turn to the right
 * (`FACING_YAW`); everything else is measured from there.
 */
export interface Point {
  x: number;
  y: number;
}
/** What the head follows: the pointer, the message box, or nothing. */
export type GazeTarget = "pointer" | "composer" | "none";
export interface Gaze {
  /** Turn left (negative) or right (positive). */
  yaw: number;
  /** Look up (negative) or down (positive). */
  pitch: number;
  /** Tilt of the head, a hair of it, so the turn does not look mechanical. */
  roll: number;
}

/** The largest turn either side of looking straight at the viewer. */
export const gazeLimits = { yaw: 0.3, pitch: 0.18, roll: 0.04 } as const;
/** Looking at the viewer, from the camera's position beside the model. */
export const FACING_YAW = 0.2;
const FACING_PITCH = -0.06;
/** Distance, in pixels, at which the head has turned as far as it will go. */
const REACH = 380;

export const noGaze: Gaze = { yaw: 0, pitch: 0, roll: 0 };

/**
 * The head angles for looking from `from` (the marmot's centre on screen) at
 * `to`. The response is soft near the middle and saturates, so a pointer at
 * the other side of the screen never twists the head past its limits.
 */
export function gazeAngles(from: Point, to: Point): Gaze {
  const dx = Math.tanh((to.x - from.x) / REACH);
  const dy = Math.tanh((to.y - from.y) / REACH);
  return {
    yaw: FACING_YAW + dx * gazeLimits.yaw,
    pitch: FACING_PITCH + dy * gazeLimits.pitch,
    roll: -dx * gazeLimits.roll,
  };
}

/** Moves `current` toward `target` by an eased step for a frame of `dt` seconds. */
export function easeGaze(current: Gaze, target: Gaze, dt: number): Gaze {
  const k = 1 - Math.exp(-Math.max(0, dt) * 7);
  return {
    yaw: current.yaw + (target.yaw - current.yaw) * k,
    pitch: current.pitch + (target.pitch - current.pitch) * k,
    roll: current.roll + (target.roll - current.roll) * k,
  };
}

/** How far apart two gazes are, as the largest difference in any angle. */
export const gazeDistance = (a: Gaze, b: Gaze) =>
  Math.max(
    Math.abs(a.yaw - b.yaw),
    Math.abs(a.pitch - b.pitch),
    Math.abs(a.roll - b.roll),
  );

/** Scales a gaze, for poses whose own clip already turns the head. */
export const scaleGaze = (g: Gaze, by: number): Gaze => ({
  yaw: g.yaw * by,
  pitch: g.pitch * by,
  roll: g.roll * by,
});
