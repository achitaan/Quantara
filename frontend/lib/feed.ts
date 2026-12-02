export interface FeedEntry {
  id: number;
  key: string;
  role: string;
  meta: Record<string, unknown>;
}

export type FeedItem<E extends FeedEntry> =
  | { kind: "exchange"; id: number; question: E; answer?: E }
  | { kind: "entry"; id: number; entry: E };

/**
 * Arranges timeline entries for the activity feed, newest first. A question
 * and the answer to it travel together as one exchange; everything else
 * (alerts, briefs, results, unprompted notes) stands alone.
 *
 * An answer belongs to a question through `meta.reply_to`, which the backend
 * sets to the question's key. Older entries without it are paired with the
 * question directly before them.
 */
export function buildFeed<E extends FeedEntry>(entries: E[]): FeedItem<E>[] {
  const sorted = [...entries].sort((a, b) => a.id - b.id);
  const byReply = new Map<string, E>();
  for (const e of sorted)
    if (e.role === "assistant" && typeof e.meta.reply_to === "string")
      byReply.set(e.meta.reply_to, e);
  const used = new Set<number>();
  const items: FeedItem<E>[] = [];
  sorted.forEach((entry, i) => {
    if (used.has(entry.id)) return;
    if (entry.role === "user") {
      let answer = byReply.get(entry.key);
      const next = sorted[i + 1];
      if (
        !answer &&
        next?.role === "assistant" &&
        typeof next.meta.reply_to !== "string" &&
        !used.has(next.id)
      )
        answer = next;
      if (answer) used.add(answer.id);
      items.push({
        kind: "exchange",
        id: Math.max(entry.id, answer?.id ?? 0),
        question: entry,
        answer,
      });
    } else if (!(entry.role === "assistant" && isClaimed(entry, sorted))) {
      items.push({ kind: "entry", id: entry.id, entry });
    }
  });
  return items.sort((a, b) => b.id - a.id);
}

/** An answer whose question is in the list is shown inside that exchange. */
function isClaimed<E extends FeedEntry>(entry: E, all: E[]) {
  const to = entry.meta.reply_to;
  return (
    typeof to === "string" && all.some((e) => e.role === "user" && e.key === to)
  );
}
