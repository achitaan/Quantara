"use client";
import { useEffect } from "react";
import { MarmotAvatar } from "@/components/marmot-avatar";
import { arrivalFor } from "@/lib/briefing";
import { routineOf } from "@/lib/routines";
import { useWorkspace } from "./workspace-provider";

/**
 * A small notice when something new arrives while you are on another screen.
 * It never moves you: "Show me" takes you to the entry on Today.
 */
export function ArrivalNotice() {
  const { agent, surface, navigate } = useWorkspace();
  const { notice, dismissNotice } = agent;
  useEffect(() => {
    if (surface === "today" && notice) dismissNotice();
  }, [surface, notice, dismissNotice]);
  const shown = notice && surface !== "today" ? notice.entry : null;
  const arrival = shown ? arrivalFor(shown) : null;
  return (
    <div className="arrival-slot" role="status" aria-live="polite">
      {shown && arrival && (
        <div className="arrival-notice" key={shown.id}>
          <MarmotAvatar size="sm" />
          <p>
            <strong>
              {shown.role === "assistant" && !routineOf(shown.meta)
                ? "Reply ready"
                : arrival.label}
            </strong>
            <span>{arrival.title}</span>
          </p>
          <button
            type="button"
            onClick={() => {
              const id = shown.id;
              dismissNotice();
              navigate("today");
              setTimeout(() => {
                const card = document.getElementById("entry-" + id);
                card?.scrollIntoView({ block: "center" });
                card?.focus({ preventScroll: true });
              }, 80);
            }}
          >
            Show me
          </button>
          <button
            type="button"
            className="notice-dismiss"
            aria-label="Dismiss notice"
            onClick={dismissNotice}
          >
            ×
          </button>
        </div>
      )}
    </div>
  );
}
