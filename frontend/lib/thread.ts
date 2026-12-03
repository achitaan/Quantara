export interface ThreadEntry {
  id: number;
  key: string;
  role: string;
  meta: Record<string, unknown>;
  created_at?: string;
}

/** Who a message is from. Alerts, briefs and results are the marmot's own. */
export type Side = "you" | "marmot";
/** Where a message sits in a run of messages from the same sender. */
export type GroupPosition = "single" | "first" | "middle" | "last";

export interface ThreadMessage<E extends ThreadEntry> {
  kind: "message";
  id: number;
  entry: E;
  side: Side;
  position: GroupPosition;
  /** The marmot's avatar is shown once per group, on its first message. */
  avatar: boolean;
  /**
   * The question this message answers, when other messages came in between
   * (otherwise the answer simply follows its question).
   */
  question?: E;
}
/** A quiet line of time: the day when it changed, and the time. */
export interface ThreadStamp {
  kind: "stamp";
  key: string;
  at: string;
  /** True when this is the first message of a new day. */
  newDay: boolean;
}
export type ThreadItem<E extends ThreadEntry> = ThreadMessage<E> | ThreadStamp;

/** Messages from one sender this close together share a group. */
export const GROUP_GAP_MS = 10 * 60_000;
/** A gap this long gets its own timestamp line. */
export const STAMP_GAP_MS = 30 * 60_000;

export const sideOf = (entry: Pick<ThreadEntry, "role">): Side =>
  entry.role === "user" ? "you" : "marmot";

const time = (iso: string) => new Date(iso).getTime();
const dayStart = (ms: number) => {
  const d = new Date(ms);
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
};

/** "Today", "Yesterday", a weekday for the past week, otherwise a date. */
export function dayLabel(iso: string, now = Date.now()): string {
  const at = new Date(iso);
  const diff = Math.round(
    (dayStart(now) - dayStart(at.getTime())) / 86_400_000,
  );
  if (diff === 0) return "Today";
  if (diff === 1) return "Yesterday";
  if (diff > 1 && diff < 7)
    return at.toLocaleDateString(undefined, { weekday: "long" });
  return at.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    ...(new Date(now).getFullYear() !== at.getFullYear()
      ? { year: "numeric" }
      : {}),
  });
}

/** "9:41 AM", in the reader's own format. */
export const clock = (iso: string) =>
  new Date(iso).toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
  });

/**
 * Arranges timeline entries as a text thread, oldest first. Each entry is one
 * message: yours on one side, everything else the marmot's on the other.
 * Consecutive messages from the same sender, close in time, form a group.
 * Day changes and long silences get a quiet timestamp line, so not every
 * bubble carries a time.
 *
 * An answer is linked to its question through `meta.reply_to`, which the
 * backend sets to the question's key. When something else landed between the
 * two, the answer carries the question so the thread can say what it replies
 * to.
 */
export function buildThread<E extends ThreadEntry>(
  entries: E[],
): ThreadItem<E>[] {
  const sorted = [...entries].sort((a, b) => a.id - b.id);
  const questions = new Map<string, E>();
  for (const e of sorted) if (e.role === "user") questions.set(e.key, e);

  const items: ThreadItem<E>[] = [];
  // Indexes into `items` of the messages in the group being built.
  let group: number[] = [];
  let last: E | undefined;
  const close = () => {
    group.forEach((index, i) => {
      const m = items[index] as ThreadMessage<E>;
      m.position =
        group.length === 1
          ? "single"
          : i === 0
            ? "first"
            : i === group.length - 1
              ? "last"
              : "middle";
      m.avatar = m.side === "marmot" && i === 0;
    });
    group = [];
  };

  sorted.forEach((entry, i) => {
    const side = sideOf(entry);
    const at = entry.created_at;
    const before = last?.created_at;
    const dayChanged =
      !!at && (!before || dayStart(time(at)) !== dayStart(time(before)));
    const silent = !!at && !!before && time(at) - time(before) >= STAMP_GAP_MS;
    if (at && (dayChanged || silent)) {
      close();
      items.push({
        kind: "stamp",
        key: "stamp-" + entry.id,
        at,
        newDay: dayChanged,
      });
    }
    const continues =
      group.length > 0 &&
      last !== undefined &&
      sideOf(last) === side &&
      !(at && before && Math.abs(time(at) - time(before)) > GROUP_GAP_MS);
    if (!continues) close();
    const replyTo =
      entry.role === "assistant" && typeof entry.meta.reply_to === "string"
        ? questions.get(entry.meta.reply_to)
        : undefined;
    const previous = sorted[i - 1];
    items.push({
      kind: "message",
      id: entry.id,
      entry,
      side,
      position: "single",
      avatar: false,
      question:
        replyTo && previous && previous.id !== replyTo.id ? replyTo : undefined,
    });
    group.push(items.length - 1);
    last = entry;
  });
  close();
  return items;
}
