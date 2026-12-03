"use client";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { marmotLine } from "@/lib/marmot-lines";
import {
  mascotTimings,
  nextMascotChange,
  resolveMascot,
  touchReactions,
  type MascotSignals,
  type MascotState,
} from "@/lib/mascot-state";
import { useWorkspace } from "./workspace-provider";

/** Where a marmot menu is open: beside the sidebar marmot or the one on Today. */
export type MenuAnchor = "rail" | "stage";

interface MenuState {
  open: boolean;
  anchor: MenuAnchor | null;
  /** What the marmot says above the menu. */
  line: string;
}

export interface MascotValue extends MascotState {
  /** How many touch reactions have played this session. */
  touches: number;
  menu: MenuState;
  /**
   * Opens or closes the menu. Opening it is also a touch: the marmot reacts,
   * unless it is still in the middle of reacting to the last one.
   */
  toggleMenu: (anchor: MenuAnchor) => void;
  closeMenu: () => void;
  /** Replaces what the marmot says above its menu, for example after an action. */
  say: (line: string) => void;
  /** Whether the marmot's note about what it is watching is in the thread. */
  watchNote: { shown: boolean; show: () => void; hide: () => void };
}

const MascotContext = createContext<MascotValue | null>(null);
const ACTIVITY_THROTTLE_MS = 5000;

/**
 * Gathers the live signals (typing, running jobs, arrivals, idleness, touches,
 * sent messages) and resolves them with the rules in `lib/mascot-state.ts`.
 * It also holds the small amount of interaction state around the marmot: its
 * menu and the note about what it is watching.
 */
export function MascotProvider({ children }: { children: ReactNode }) {
  const { agent, arrivals, jobsLive } = useWorkspace();
  const [now, setNow] = useState(() => Date.now());
  const sessionStart = useRef(Date.now());
  const [lastActivity, setLastActivity] = useState(() => Date.now());
  const [touch, setTouch] = useState<{ at: number; count: number } | null>(
    null,
  );
  const [menu, setMenu] = useState<MenuState>({
    open: false,
    anchor: null,
    line: "",
  });
  const [watchNote, setWatchNote] = useState(false);
  useEffect(() => {
    let last = Date.now();
    const touchActivity = () => {
      const stamp = Date.now();
      if (stamp - last < ACTIVITY_THROTTLE_MS) return;
      last = stamp;
      setLastActivity(stamp);
      setNow(stamp);
    };
    const events = ["pointerdown", "keydown", "pointermove", "scroll"] as const;
    events.forEach((e) =>
      window.addEventListener(e, touchActivity, { passive: true }),
    );
    return () =>
      events.forEach((e) => window.removeEventListener(e, touchActivity));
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
    touchedAt: touch?.at ?? null,
    touchKind:
      touchReactions[((touch?.count ?? 1) - 1) % touchReactions.length],
    sentAt: agent.sentAt,
  };
  const state = resolveMascot(signals);
  const key = JSON.stringify([
    signals.typingAt,
    signals.arrivedAt,
    signals.lastActivity,
    signals.touchedAt,
    signals.sentAt,
    state.reason,
  ]);
  useEffect(() => {
    const wait = nextMascotChange({ ...signals, now: Date.now() });
    if (wait === null) return;
    const timer = setTimeout(() => setNow(Date.now()), wait);
    return () => clearTimeout(timer);
    // `key` captures every signal that moves a time window.
  }, [key, now]);

  // Refs let the menu handlers read the latest values without being rebuilt.
  const touchRef = useRef(touch);
  touchRef.current = touch;
  const menuRef = useRef(menu);
  menuRef.current = menu;
  const lineRef = useRef({
    unseen: arrivals.unseen,
    working: running.length > 0,
    resting: state.reason === "resting",
    watching: agent.watches
      ? agent.watches.filter((w) => w.enabled).length
      : null,
  });
  lineRef.current = {
    unseen: arrivals.unseen,
    working: running.length > 0,
    resting: state.reason === "resting",
    watching: agent.watches
      ? agent.watches.filter((w) => w.enabled).length
      : null,
  };

  const toggleMenu = useCallback((anchor: MenuAnchor) => {
    const current = menuRef.current;
    if (current.open && current.anchor === anchor) {
      menuRef.current = { ...current, open: false };
      setMenu(menuRef.current);
      return;
    }
    // A touch starts a gesture only when the last one has finished, so quick
    // repeated clicks never queue up animations.
    const stamp = Date.now();
    const previous = touchRef.current;
    const reacts = !previous || stamp - previous.at >= mascotTimings.touchMs;
    const count = (previous?.count ?? 0) + (reacts ? 1 : 0);
    if (reacts) {
      touchRef.current = { at: stamp, count };
      setTouch(touchRef.current);
      setNow(stamp);
    }
    menuRef.current = {
      open: true,
      anchor,
      line:
        reacts || !current.line
          ? marmotLine({ ...lineRef.current, count })
          : current.line,
    };
    setMenu(menuRef.current);
  }, []);
  const closeMenu = useCallback(() => {
    if (!menuRef.current.open) return;
    menuRef.current = { ...menuRef.current, open: false };
    setMenu(menuRef.current);
  }, []);
  const say = useCallback((line: string) => {
    menuRef.current = { ...menuRef.current, line };
    setMenu(menuRef.current);
  }, []);

  const value: MascotValue = {
    ...state,
    touches: touch?.count ?? 0,
    menu,
    toggleMenu,
    closeMenu,
    say,
    watchNote: {
      shown: watchNote,
      show: () => setWatchNote(true),
      hide: () => setWatchNote(false),
    },
  };
  return (
    <MascotContext.Provider value={value}>{children}</MascotContext.Provider>
  );
}

export function useMascot(): MascotValue {
  const value = useContext(MascotContext);
  if (!value)
    throw new Error("useMascot must be used inside <MascotProvider>.");
  return value;
}
