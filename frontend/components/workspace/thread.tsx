"use client";
import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { MarmotAvatar } from "@/components/marmot-avatar";
import { Message, Stamp, type Delivery } from "@/components/agent/message";
import { LiveReply } from "@/components/agent/reasoning-trail";
import { arrivalFor } from "@/lib/briefing";
import { buildThread } from "@/lib/thread";
import { useMascot } from "./mascot-context";
import { Result } from "./result";
import { useBriefing } from "./use-briefing";
import { useWorkspace } from "./workspace-provider";

const render = (value: unknown) => <Result value={value} />;
/** Within this distance of the end, the thread keeps following new messages. */
const FOLLOW_PX = 96;

const reduceMotion = () =>
  typeof matchMedia === "function" &&
  matchMedia("(prefers-reduced-motion: reduce)").matches;

/**
 * The conversation with the marmot: one scrolling pane holding whatever the
 * screen puts above it (`head`) and then the messages, oldest first, with the
 * newest at the bottom like any messaging app.
 *
 * It opens at the latest message, follows new ones while you are at the end,
 * and otherwise offers a button instead of moving you. Earlier messages load at
 * the top without moving what you are reading.
 */
export function Thread({ head }: { head: ReactNode }) {
  const { agent, arrivals, jobsLive, openTool } = useWorkspace();
  const mascot = useMascot();
  const briefing = useBriefing();
  const scroller = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  const previous = useRef({ height: 0, first: 0, last: 0, live: 0 });
  const [away, setAway] = useState(0);
  const [announce, setAnnounce] = useState("");
  const announced = useRef(0);

  const items = useMemo(() => buildThread(agent.entries), [agent.entries]);
  const messages = items.filter((i) => i.kind === "message");
  const firstId = messages[0]?.id ?? 0;
  const lastId = messages.at(-1)?.id ?? 0;
  const live = jobsLive.filter(
    (j) => j.operation === "chat" && ["running", "queued"].includes(j.status),
  );
  const now = Date.now();

  // The first message that came in since you were last here gets a marker.
  const newIds = new Set(arrivals.arrived.map((e) => e.id));
  const firstNew = messages.find((m) => newIds.has(m.id))?.id;
  const jobs = new Map(jobsLive.map((j) => [j.id, j]));
  const deliveryFor = (id: string | undefined): Delivery | undefined => {
    const job = id ? jobs.get(id) : undefined;
    if (!job || job.operation !== "chat") return undefined;
    if (["running", "queued"].includes(job.status)) return { state: "sent" };
    if (["failed", "cancelled"].includes(job.status))
      return { state: "stopped", jobId: job.id, error: job.error ?? "" };
    return undefined;
  };

  const toEnd = (smooth: boolean) => {
    const el = scroller.current;
    if (!el) return;
    el.scrollTo({
      top: el.scrollHeight,
      behavior: smooth && !reduceMotion() ? "smooth" : "auto",
    });
  };

  // Keep the reading position through every change to the list.
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const was = previous.current;
    if (was.height === 0 && (lastId || live.length)) {
      el.scrollTop = el.scrollHeight;
      following.current = true;
    } else if (firstId && was.first && firstId < was.first) {
      // Earlier messages were added above: keep what was on screen in place.
      el.scrollTop += el.scrollHeight - was.height;
    } else if (lastId > was.last || live.length > was.live) {
      if (following.current) toEnd(true);
      else if (lastId > was.last) setAway((n) => n + 1);
    }
    previous.current = {
      height: el.scrollHeight,
      first: firstId,
      last: lastId,
      live: live.length,
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [firstId, lastId, live.length]);

  // Something grew (a result loaded, the box resized): stay at the end if there.
  useEffect(() => {
    const el = scroller.current;
    const inner = el?.firstElementChild;
    if (!el || !inner || typeof ResizeObserver === "undefined") return;
    const watcher = new ResizeObserver(() => {
      if (following.current) el.scrollTop = el.scrollHeight;
      previous.current.height = el.scrollHeight;
    });
    watcher.observe(inner);
    watcher.observe(el);
    return () => watcher.disconnect();
  }, []);

  // Opening a section by hand is reading, not new content to follow. The
  // toggle event does not bubble, so it is caught on the way down.
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const reading = () => {
      following.current = false;
    };
    el.addEventListener("toggle", reading, true);
    return () => el.removeEventListener("toggle", reading, true);
  }, []);

  // After you send, go to the end and follow the reply.
  const { pendingReveal, clearReveal } = agent;
  useEffect(() => {
    if (!pendingReveal) return;
    following.current = true;
    setAway(0);
    toEnd(false);
    clearReveal();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingReveal, clearReveal]);

  // Say what the marmot just sent, for screen readers.
  useEffect(() => {
    if (!agent.loaded) return;
    const entry = agent.entries.at(-1);
    if (!entry) return;
    if (announced.current === 0) {
      announced.current = entry.id;
      return;
    }
    if (entry.id > announced.current && entry.role !== "user") {
      announced.current = entry.id;
      const a = arrivalFor(entry);
      setAnnounce(`Quantara: ${a.label}. ${a.title}`);
    }
  }, [agent.loaded, agent.entries]);

  function onScroll() {
    const el = scroller.current;
    if (!el) return;
    const near = el.scrollHeight - el.scrollTop - el.clientHeight < FOLLOW_PX;
    following.current = near;
    if (near) setAway(0);
  }

  return (
    <div className="thread-pane">
      <div
        className="thread-scroll"
        ref={scroller}
        onScroll={onScroll}
        tabIndex={0}
        role="region"
        aria-label="Conversation"
      >
        <div className="thread-inner">
          {head}
          {agent.hasEarlier && (
            <button
              type="button"
              className="more-link"
              onClick={() => void agent.loadEarlier()}
            >
              Earlier messages
            </button>
          )}
          {!agent.loaded && !agent.error && (
            <p className="quiet-note" role="status">
              Loading…
            </p>
          )}
          <ol className="thread" aria-label="Messages">
            {items.map((item) =>
              item.kind === "stamp" ? (
                <Stamp
                  key={item.key}
                  at={item.at}
                  newDay={item.newDay}
                  now={now}
                />
              ) : (
                <ThreadItem
                  key={item.id}
                  marker={item.id === firstNew ? arrivals.count : 0}
                >
                  <Message
                    item={item}
                    now={now}
                    render={render}
                    open={openTool}
                    ask={(prompt) => void agent.send(prompt)}
                    actionable={item.id === lastId}
                    delivery={
                      item.side === "you"
                        ? deliveryFor(
                            typeof item.entry.meta.job_id === "string"
                              ? item.entry.meta.job_id
                              : undefined,
                          )
                        : undefined
                    }
                    onRetry={(id) => void agent.retry(id)}
                  />
                </ThreadItem>
              ),
            )}
            {mascot.watchNote.shown && (
              <li className="msg marmot local" id="watch-note" tabIndex={-1}>
                <div className="msg-avatar">
                  <MarmotAvatar size="sm" />
                </div>
                <div className="msg-col">
                  <div className="bubble">
                    <span className="sr-only">Quantara. </span>
                    <div className="bubble-body">
                      {briefing.watching.length ? (
                        <>
                          <p>I’m watching:</p>
                          <ul>
                            {briefing.watching.map((w) => (
                              <li key={w.id}>
                                <strong>{w.symbol}</strong> {w.rule}
                                {" · "}
                                {w.status}
                              </li>
                            ))}
                          </ul>
                        </>
                      ) : (
                        <p>
                          {agent.watches === null
                            ? "Checking what I’m watching…"
                            : "I’m not watching anything yet."}
                        </p>
                      )}
                    </div>
                  </div>
                  <div className="attach-row">
                    <button
                      type="button"
                      className="attach tool-chip"
                      onClick={() => openTool("watches")}
                    >
                      {briefing.watching.length
                        ? "Edit watches"
                        : "Set a market watch"}{" "}
                      <span aria-hidden="true">↗</span>
                    </button>
                    <button
                      type="button"
                      className="attach tool-chip quiet"
                      onClick={mascot.watchNote.hide}
                    >
                      Dismiss
                    </button>
                  </div>
                </div>
              </li>
            )}
            {live.map((job) => (
              <LiveReply
                key={job.id}
                job={job}
                onStop={(id) => void agent.cancel(id)}
              />
            ))}
          </ol>
        </div>
      </div>
      {away > 0 && (
        <button
          type="button"
          className="jump-latest"
          onClick={() => {
            following.current = true;
            setAway(0);
            toEnd(true);
          }}
        >
          New messages <span aria-hidden="true">↓</span>
        </button>
      )}
      <div className="sr-only" role="status" aria-live="polite">
        {announce}
      </div>
    </div>
  );
}

/** Adds the “new” marker in front of the first message that just arrived. */
function ThreadItem({
  marker,
  children,
}: {
  marker: number;
  children: ReactNode;
}) {
  return (
    <>
      {marker > 0 && (
        <li className="new-marker">
          <span>{marker} new</span>
        </li>
      )}
      {children}
    </>
  );
}
