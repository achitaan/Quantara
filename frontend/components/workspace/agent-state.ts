"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, type Job } from "@/lib/client";
import type { components } from "@/lib/api-types";
import type { BriefWatch } from "@/lib/briefing";

export type Entry = Omit<components["schemas"]["Message"], "created_at"> & {
  created_at?: string;
};
type History = Omit<components["schemas"]["History"], "entries"> & {
  entries: Entry[];
};

/** Roles whose arrival is worth showing the user, as opposed to their own question. */
const notable = new Set(["assistant", "action", "watch", "brief"]);

export interface Arrival {
  entry: Entry;
  at: number;
}

/**
 * The single companion timeline: loading, the four-second poll, sending a
 * message, stopping and retrying. It lives for as long as the user is signed
 * in, so the ask bar, the feed and the mascot all read the same data.
 */
export function useAgentState({
  user,
  jobs,
  addJob,
  portfolio,
  dataset,
  useRag,
  isOwnJob,
  onSent,
}: {
  user: string | null;
  /** Jobs with their live details already merged in. */
  jobs: Job[];
  addJob: (job: Job) => void;
  portfolio: string;
  dataset: string;
  useRag: boolean;
  isOwnJob: (jobId: string) => boolean;
  /** Called after a message was accepted, so the app can show the reply. */
  onSent: () => void;
}) {
  const [entries, setEntries] = useState<Entry[]>([]),
    [before, setBefore] = useState<number | null>(null),
    [loaded, setLoaded] = useState(false);
  const [draft, setDraftValue] = useState(""),
    [deepResearch, setDeepResearch] = useState(false),
    [lastEditAt, setLastEditAt] = useState<number | null>(null),
    [sending, setSending] = useState(false),
    [error, setError] = useState("");
  const [arrivedAt, setArrivedAt] = useState<number | null>(null),
    [sentAt, setSentAt] = useState<number | null>(null),
    [notice, setNotice] = useState<Arrival | null>(null);
  const [watches, setWatches] = useState<BriefWatch[] | null>(null);
  // Counts messages sent, so Today can bring the reply being worked on into view.
  const [pendingReveal, setPendingReveal] = useState(false);
  const sendKey = useRef({ text: "", id: "" }),
    requesting = useRef(false),
    newest = useRef(0),
    firstLoad = useRef(true),
    known = useRef(new Set<number>()),
    alive = useRef(false);
  const ownJob = useRef(isOwnJob);
  ownJob.current = isOwnJob;

  const chat = jobs.find(
    (j) =>
      j.operation === "chat" &&
      (j.status === "running" || j.status === "queued"),
  );

  const refresh = useCallback(async () => {
    if (requesting.current) return;
    requesting.current = true;
    try {
      const initial = firstLoad.current;
      let page: History;
      do {
        page = await api<History>(
          "companion/timeline" + (initial ? "" : "?after=" + newest.current),
        );
        if (!alive.current) return;
        if (initial) {
          setBefore(page.before ?? null);
          firstLoad.current = false;
        }
        if (page.entries.length) {
          newest.current = Math.max(
            newest.current,
            ...page.entries.map((e) => e.id),
          );
          const fresh = page.entries.filter((e) => !known.current.has(e.id));
          page.entries.forEach((e) => known.current.add(e.id));
          if (!initial) {
            const notableFresh = fresh.filter((e) => notable.has(e.role));
            if (notableFresh.length) setArrivedAt(Date.now());
            const outside = notableFresh.filter(
              (e) =>
                !(
                  typeof e.meta.job_id === "string" &&
                  ownJob.current(e.meta.job_id) &&
                  e.role !== "assistant"
                ),
            );
            const last = outside.at(-1);
            if (last) setNotice({ entry: last, at: Date.now() });
          }
          setEntries((prev) =>
            Array.from(
              new Map(
                [...prev, ...page.entries].map((e) => [e.id, e]),
              ).values(),
            ).sort((a, b) => a.id - b.id),
          );
        }
      } while (!initial && page.entries.length === 40);
      setLoaded(true);
    } finally {
      requesting.current = false;
    }
  }, []);

  // A new account starts from an empty timeline.
  useEffect(() => {
    setEntries([]);
    setBefore(null);
    setLoaded(false);
    setNotice(null);
    setArrivedAt(null);
    setSentAt(null);
    setWatches(null);
    firstLoad.current = true;
    newest.current = 0;
    known.current = new Set();
  }, [user]);

  useEffect(() => {
    if (!user) return;
    alive.current = true;
    const run = () => {
      if (!document.hidden) void refresh().catch((e) => setError(e.message));
    };
    run();
    const timer = setInterval(run, 4000);
    window.addEventListener("focus", run);
    return () => {
      alive.current = false;
      clearInterval(timer);
      window.removeEventListener("focus", run);
    };
  }, [refresh, user]);

  // Fetch straight away when a job starts, finishes or fails.
  const status = jobs.map((j) => j.id + j.status).join("|");
  useEffect(() => {
    if (user) void refresh().catch((e) => setError(e.message));
  }, [status, refresh, user]);

  const refreshWatches = useCallback(async () => {
    try {
      setWatches(await api<BriefWatch[]>("companion/watches"));
    } catch {
      // The briefing simply leaves the watch list out when it cannot load.
    }
  }, []);

  const clearReveal = useCallback(() => setPendingReveal(false), []);
  // An entry the user just caused (for example "Run now") is not news to them.
  const acknowledge = useCallback((id: number) => {
    known.current.add(id);
  }, []);

  function setDraft(value: string) {
    setDraftValue(value);
    setLastEditAt(value.trim() ? Date.now() : null);
  }

  async function send(shortcut?: string) {
    const message = shortcut ?? draft.trim();
    if (!message || sending || chat) return false;
    setSending(true);
    setError("");
    // Deep research belongs to the message you typed, not to a shortcut.
    const deep = !shortcut && deepResearch;
    const identity = message + (deep ? "\u0000deep" : "");
    if (sendKey.current.text !== identity)
      sendKey.current = { text: identity, id: crypto.randomUUID() };
    try {
      const job = await api<Job>("companion/messages", {
        turn_id: sendKey.current.id,
        message,
        portfolio_id: portfolio || null,
        dataset_id: dataset || null,
        use_rag: useRag,
        deep_research: deep,
      });
      addJob(job);
      if (!shortcut) {
        setDraftValue((current) => (current.trim() === message ? "" : current));
        setLastEditAt(null);
        // A slow, thorough run is opt-in each time.
        setDeepResearch(false);
      }
      sendKey.current = { text: "", id: "" };
      onSent();
      setSentAt(Date.now());
      setPendingReveal(true);
      await refresh();
      return true;
    } catch (e) {
      setError(e instanceof Error ? e.message : "Message could not be sent.");
      return false;
    } finally {
      setSending(false);
    }
  }

  async function catchUp() {
    if (sending || chat) {
      setError(
        "Your current reply is still running. Try the catch-up when it finishes.",
      );
      return;
    }
    await send("Catch me up");
  }

  async function loadEarlier() {
    try {
      const page = await api<History>("companion/timeline?before=" + before);
      page.entries.forEach((e) => known.current.add(e.id));
      setEntries((prev) =>
        Array.from(
          new Map([...page.entries, ...prev].map((e) => [e.id, e])).values(),
        ).sort((a, b) => a.id - b.id),
      );
      setBefore(page.before ?? null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "History unavailable.");
    }
  }

  async function control(jobId: string, action: "cancel" | "retry") {
    try {
      addJob(await api<Job>("jobs/" + jobId + "/" + action, {}));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Request failed.");
    }
  }

  return {
    entries,
    loaded,
    hasEarlier: before !== null && before > 0,
    draft,
    setDraft,
    deepResearch,
    setDeepResearch,
    lastEditAt,
    sending,
    chat,
    error,
    setError,
    arrivedAt,
    sentAt,
    notice,
    pendingReveal,
    clearReveal,
    acknowledge,
    refresh,
    dismissNotice: () => setNotice(null),
    watches,
    refreshWatches,
    send,
    catchUp,
    loadEarlier,
    cancel: (id: string) => control(id, "cancel"),
    retry: (id: string) => control(id, "retry"),
  };
}

export type AgentState = ReturnType<typeof useAgentState>;
