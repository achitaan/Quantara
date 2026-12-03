/**
 * What the marmot says when you touch it. The line comes from the real state
 * of the workspace first (new updates, work in progress, resting), and from a
 * short rotation of calm greetings otherwise, so a second touch does not
 * repeat the first. It never states a figure; numbers come from recorded data
 * elsewhere.
 */
export interface LineInput {
  /** Proactive updates not seen yet. */
  unseen: number;
  /** A job is queued or running. */
  working: boolean;
  /** The marmot has been resting. */
  resting: boolean;
  /** Symbols being watched, or null while that is still loading. */
  watching: number | null;
  /** How many times it has been touched this session, starting at 1. */
  count: number;
}

const greetings = [
  "Hello. I’m keeping watch.",
  "What shall we look at?",
  "Ask me anything.",
  "Still checking the numbers.",
] as const;

export function marmotLine(input: LineInput): string {
  const turn = Math.max(0, input.count - 1);
  if (input.unseen > 0) {
    const things =
      input.unseen === 1 ? "one new thing" : `${input.unseen} new things`;
    return turn % 2 === 0
      ? `I have ${things} for you.`
      : "Shall I catch you up?";
  }
  if (input.working)
    return turn % 2 === 0 ? "Still working on it." : "Give me a moment.";
  if (input.resting && turn === 0) return "I was resting. What do you need?";
  if (input.watching && turn % 3 === 2)
    return `I’m watching ${input.watching} ${input.watching === 1 ? "symbol" : "symbols"} for you.`;
  return greetings[turn % greetings.length];
}
