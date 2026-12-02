"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/client";
import { lastCatchUp, type BriefEntry } from "@/lib/briefing";
import type { Inbox } from "@/lib/routines";

/**
 * "Since you were last here", from the backend inbox.
 *
 * The server keeps one marker per account: the newest proactive entry (price
 * alerts, briefs and routine posts) the user has looked at. `GET
 * companion/inbox` says how many are after it and returns the newest few;
 * `POST companion/inbox/seen` moves the marker forward, never back.
 *
 * Screens read three things:
 * - `unseen`: how many are still unread. It falls to zero a few seconds
 *   after Today has been on screen, and drives the sidebar badge and the
 *   marmot's Alert pose.
 * - `arrived` and `count`: what came in during this visit, for the "Since
 *   you were last here" list. The list keeps what the inbox reported when
 *   the page opened, so it stays readable after the entries are marked seen.
 *   `count` can be larger than `arrived`, because the inbox lists at most
 *   five entries per request.
 *
 * A delivered "catch me up" counts as having shown everything up to the
 * entry it covered, so the marker moves forward for that too.
 */
const SEEN_AFTER_MS = 4000;
const POLL_MS = 20000;

const isInbox = (value: unknown): value is Inbox =>
  Boolean(value) &&
  typeof (value as Inbox).unseen_count === "number" &&
  Array.isArray((value as Inbox).entries);

export function useArrivals({
  user,
  newestId,
  entries,
  onToday,
}: {
  user: string | null;
  /** The newest timeline entry id; a change is a good moment to ask again. */
  newestId: number;
  entries: BriefEntry[];
  onToday: boolean;
}) {
  const [inbox, setInbox] = useState<Inbox | null>(null);
  const [kept, setKept] = useState<BriefEntry[]>([]);
  const [hidden, setHidden] = useState(0);
  const [visible, setVisible] = useState(true);
  const [asked, setAsked] = useState(false);
  const opened = useRef(false);
  const generation = useRef(0);
  const marking = useRef(false);

  const take = useCallback((next: Inbox) => {
    // Anything that is not an inbox is ignored, never half-used.
    if (!isInbox(next)) return;
    setInbox(next);
    setKept((prev) => {
      const known = new Set(prev.map((e) => e.id));
      const fresh = next.entries.filter((e) => !known.has(e.id));
      return fresh.length
        ? [...prev, ...fresh].sort((a, b) => a.id - b.id)
        : prev;
    });
    if (!opened.current) {
      opened.current = true;
      setHidden(Math.max(0, next.unseen_count - next.entries.length));
    }
  }, []);

  const refresh = useCallback(async () => {
    const run = generation.current;
    try {
      const next = await api<Inbox>("companion/inbox");
      if (run === generation.current) take(next);
    } catch {
      // Without the inbox the briefing simply has nothing new to report.
    } finally {
      if (run === generation.current) setAsked(true);
    }
  }, [take]);

  // A different account starts again.
  useEffect(() => {
    generation.current++;
    opened.current = false;
    setInbox(null);
    setKept([]);
    setHidden(0);
    setAsked(false);
  }, [user]);

  useEffect(() => {
    if (!user) return;
    void refresh();
    const timer = setInterval(() => {
      if (!document.hidden) void refresh();
    }, POLL_MS);
    const onFocus = () => void refresh();
    window.addEventListener("focus", onFocus);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", onFocus);
    };
  }, [user, refresh]);
  // Something new in the timeline may be something for the inbox.
  useEffect(() => {
    if (user && newestId > 0) void refresh();
  }, [user, newestId, refresh]);

  useEffect(() => {
    const update = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);

  const markSeen = useCallback(
    async (entryId: number) => {
      if (marking.current) return;
      marking.current = true;
      const run = generation.current;
      try {
        const next = await api<Inbox>("companion/inbox/seen", {
          entry_id: entryId,
        });
        if (run === generation.current) take(next);
      } catch {
        // The marker is a convenience; the next look tries again.
      } finally {
        marking.current = false;
      }
    },
    [take],
  );

  const catchUp = useMemo(() => lastCatchUp(entries), [entries]);
  const unseen = inbox?.unseen_count ?? 0;
  const newest = inbox?.entries[0]?.id ?? 0;

  // Today was on screen for a few seconds: everything it listed is seen.
  useEffect(() => {
    if (!user || !onToday || !visible || !unseen || !newest) return;
    const timer = setTimeout(() => void markSeen(newest), SEEN_AFTER_MS);
    return () => clearTimeout(timer);
  }, [user, onToday, visible, unseen, newest, markSeen]);

  // A catch-up reply already told the user about everything up to its cutoff.
  const lastSeen = inbox?.last_seen_id ?? 0;
  useEffect(() => {
    if (user && unseen > 0 && catchUp > lastSeen) void markSeen(catchUp);
  }, [user, unseen, catchUp, lastSeen, markSeen]);

  const arrived = useMemo(
    () => kept.filter((e) => e.id > catchUp),
    [kept, catchUp],
  );
  const covered = kept.length > arrived.length;
  return {
    arrived,
    count: arrived.length + (covered ? 0 : hidden),
    unseen,
    /** True once the inbox has answered, or failed to. */
    loaded: asked,
    refresh,
  };
}
