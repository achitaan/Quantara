"use client";
import {
  useEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type RefObject,
} from "react";
import { api } from "@/lib/client";
import { statusWord, type RoutineRun } from "@/lib/routines";
import { useMascot, type MenuAnchor } from "./mascot-context";
import { useBriefing, useSuggestionRunner } from "./use-briefing";
import { useWorkspace } from "./workspace-provider";

interface Item {
  id: string;
  label: string;
  hint?: string;
  disabled?: boolean;
  run: () => void | Promise<void>;
}

/** What the marmot can do right now, from the account's real state. */
function useItems(close: () => void): Item[] {
  const { agent, arrivals, navigate } = useWorkspace();
  const mascot = useMascot();
  const briefing = useBriefing();
  const runSuggestion = useSuggestionRunner();
  const [running, setRunning] = useState(false);
  const busy = Boolean(agent.chat) || agent.sending;
  const newCount = briefing.arrivals.length + briefing.moreArrivals;

  async function morningBrief() {
    setRunning(true);
    mascot.say("Writing it now.");
    try {
      const result = await api<RoutineRun>(
        "companion/routines/morning_brief/run",
        {},
      );
      if (result.entry) agent.acknowledge(result.entry.id);
      await Promise.all([
        agent.refresh().catch(() => undefined),
        arrivals.refresh(),
      ]);
      if (result.entry) {
        const id = result.entry.id;
        close();
        navigate("today");
        setTimeout(() => {
          const card = document.getElementById("entry-" + id);
          card?.scrollIntoView({ block: "center" });
          card?.focus({ preventScroll: true });
        }, 140);
      } else {
        mascot.say(statusWord[result.status] + ". " + result.message);
      }
    } catch {
      mascot.say("I couldn’t run it just now. Try again from Settings.");
    } finally {
      setRunning(false);
    }
  }

  const suggestions: Item[] = briefing.suggestions
    .filter((s) => s.action.kind !== "catch-up")
    .slice(0, 2)
    .map((s) => ({
      id: s.id,
      label: s.title,
      hint: "Suggested",
      run: () => {
        close();
        runSuggestion(s.action);
      },
    }));
  return [
    ...suggestions,
    {
      id: "catch-up",
      label: "Catch me up",
      hint: busy
        ? "After the current reply"
        : newCount
          ? newCount + " new"
          : "Cited recap",
      disabled: busy,
      run: () => {
        close();
        void agent.catchUp();
      },
    },
    {
      id: "watching",
      label: "What are you watching?",
      hint: briefing.watching.length
        ? briefing.watching.length +
          (briefing.watching.length === 1 ? " symbol" : " symbols")
        : agent.watches === null
          ? "Checking"
          : "Nothing yet",
      run: () => {
        close();
        navigate("today");
        mascot.watchNote.show();
      },
    },
    {
      id: "morning-brief",
      label: "Run my morning brief now",
      hint: running ? "Working" : "Posts to Today",
      disabled: running,
      run: morningBrief,
    },
    {
      id: "tools",
      label: "Open tools",
      run: () => {
        close();
        navigate("tools");
      },
    },
  ];
}

/**
 * What the marmot says and offers when you touch it: a line from its real
 * state, then the things it can do right now. It follows the menu button
 * pattern: arrow keys move between items, Home and End jump, Escape closes
 * and returns focus to the marmot, and so does choosing an item.
 */
export function MarmotMenu({
  anchor,
  id,
  trigger,
}: {
  anchor: MenuAnchor;
  id: string;
  /** The button that opened it, when it can take focus. */
  trigger?: RefObject<HTMLElement | null>;
}) {
  const mascot = useMascot();
  const panel = useRef<HTMLDivElement>(null);
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const [active, setActive] = useState(0);
  // Closing from a choice or Escape hands focus back to the marmot.
  const close = () => {
    mascot.closeMenu();
    trigger?.current?.focus({ preventScroll: true });
  };
  const items = useItems(close);

  useEffect(() => {
    refs.current[0]?.focus({ preventScroll: true });
    const outside = (event: PointerEvent) => {
      const target = event.target as Node;
      if (panel.current?.contains(target) || trigger?.current?.contains(target))
        return;
      mascot.closeMenu();
    };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
    // Runs once per opening.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function move(to: number) {
    const next = (to + items.length) % items.length;
    setActive(next);
    refs.current[next]?.focus({ preventScroll: true });
  }
  function onKeyDown(event: KeyboardEvent) {
    const keys: Record<string, () => void> = {
      ArrowDown: () => move(active + 1),
      ArrowUp: () => move(active - 1),
      Home: () => move(0),
      End: () => move(items.length - 1),
      Escape: close,
      Tab: () => mascot.closeMenu(),
    };
    const act = keys[event.key];
    if (!act) return;
    if (event.key !== "Tab") event.preventDefault();
    act();
  }

  return (
    <div
      className="marmot-pop"
      data-anchor={anchor}
      ref={panel}
      onKeyDown={onKeyDown}
      // The stage's own click toggles the menu; clicks inside must not.
      onClick={(event) => event.stopPropagation()}
    >
      <p className="marmot-line" id={id + "-line"}>
        {mascot.menu.line}
      </p>
      <div
        role="menu"
        id={id}
        aria-label="What I can do"
        aria-describedby={id + "-line"}
      >
        {items.map((item, i) => (
          <button
            key={item.id}
            ref={(el) => {
              refs.current[i] = el;
            }}
            type="button"
            role="menuitem"
            tabIndex={i === active ? 0 : -1}
            aria-disabled={item.disabled || undefined}
            onClick={() => {
              if (item.disabled) return;
              void item.run();
            }}
          >
            <span>{item.label}</span>
            {item.hint && <small>{item.hint}</small>}
          </button>
        ))}
      </div>
    </div>
  );
}
