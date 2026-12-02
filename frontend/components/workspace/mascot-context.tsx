"use client";
import {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  nextMascotChange,
  resolveMascot,
  type MascotSignals,
  type MascotState,
} from "@/lib/mascot-state";
import { useWorkspace } from "./workspace-provider";

const MascotContext = createContext<MascotState | null>(null);
const ACTIVITY_THROTTLE_MS = 5000;

/**
 * Gathers the live signals (typing, running jobs, arrivals, idleness) and
 * resolves them with the rules in `lib/mascot-state.ts`.
 */
export function MascotProvider({ children }: { children: ReactNode }) {
  const { agent, arrivals, jobsLive } = useWorkspace();
  const [now, setNow] = useState(() => Date.now());
  const sessionStart = useRef(Date.now());
  const [lastActivity, setLastActivity] = useState(() => Date.now());
  useEffect(() => {
    let last = Date.now();
    const touch = () => {
      const stamp = Date.now();
      if (stamp - last < ACTIVITY_THROTTLE_MS) return;
      last = stamp;
      setLastActivity(stamp);
      setNow(stamp);
    };
    const events = ["pointerdown", "keydown", "pointermove", "scroll"] as const;
    events.forEach((e) => window.addEventListener(e, touch, { passive: true }));
    return () => events.forEach((e) => window.removeEventListener(e, touch));
  }, []);
  const running = jobsLive.filter(
    (j) =>
      (j.status === "running" || j.status === "queued") &&
      j.operation !== "paper_poll",
  );
  const signals: MascotSignals = {
    now,
    sessionStart: sessionStart.current,
    lastActivity,
    typingAt: agent.lastEditAt,
    working: running.length > 0,
    workingLabel: (agent.chat ?? running[0])?.message,
    arrivedAt: agent.arrivedAt,
    unseen: arrivals.unseen,
  };
  const state = resolveMascot(signals);
  const key = JSON.stringify([
    signals.typingAt,
    signals.arrivedAt,
    signals.lastActivity,
    state.reason,
  ]);
  useEffect(() => {
    const wait = nextMascotChange({ ...signals, now: Date.now() });
    if (wait === null) return;
    const timer = setTimeout(() => setNow(Date.now()), wait);
    return () => clearTimeout(timer);
    // `key` captures every signal that moves a time window.
  }, [key, now]);
  return (
    <MascotContext.Provider value={state}>{children}</MascotContext.Provider>
  );
}

export function useMascot(): MascotState {
  const value = useContext(MascotContext);
  if (!value)
    throw new Error("useMascot must be used inside <MascotProvider>.");
  return value;
}
