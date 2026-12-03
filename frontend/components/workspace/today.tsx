"use client";
import { useEffect, useRef, useSyncExternalStore } from "react";
import { Marmot, type Pose } from "@/components/marmot";
import { useMascot } from "./mascot-context";
import { MarmotMenu } from "./mascot-menu";
import { AskBar } from "./ask-bar";
import { Thread } from "./thread";
import { useBriefing, useHomeScreen } from "./use-briefing";
import { useSurfaceFocus } from "./use-surface-focus";
import { useWorkspace } from "./workspace-provider";

/** The big marmot follows the same state as the sidebar, but presents when idle. */
function stagePose(reason: string, pose: Pose, firstRun: boolean): Pose {
  if (
    [
      "touched",
      "acknowledged",
      "listening",
      "research",
      "alert",
      "resting",
    ].includes(reason)
  )
    return pose;
  return firstRun ? "Welcome" : "Presenting";
}

const wideQuery = "(min-width: 761px)";
const subscribe = (notify: () => void) => {
  const list = matchMedia(wideQuery);
  list.addEventListener("change", notify);
  return () => list.removeEventListener("change", notify);
};
/** True on a screen wide enough for the sidebar layout. */
const useWide = () =>
  useSyncExternalStore(
    subscribe,
    () => matchMedia(wideQuery).matches,
    () => true,
  );

/**
 * Today is a conversation. Above the messages sits the marmot with one calm
 * line, and, before anything has been said, the message box itself. What
 * arrived since you were last here is in the thread, with a “new” marker.
 */
export function Today() {
  const { agent } = useWorkspace();
  const mascot = useMascot();
  const briefing = useBriefing();
  const wide = useWide();
  const title = useSurfaceFocus<HTMLHeadingElement>();
  const stage = useRef<HTMLDivElement>(null);
  const { refreshWatches } = agent;
  const newestId = agent.entries.reduce((m, e) => Math.max(m, e.id), 0);
  // Watches are read fresh whenever Today opens or something new arrives.
  useEffect(() => {
    void refreshWatches();
  }, [refreshWatches, newestId]);

  const failedLoad = !agent.loaded && agent.error;
  const headline = failedLoad
    ? "I couldn’t load your timeline."
    : briefing.headline;
  const lead = failedLoad ? agent.error : briefing.lead;
  const home = useHomeScreen();
  const menuOpen = mascot.menu.open && mascot.menu.anchor === "stage";

  const head = (
    <header className="hello">
      {wide && (
        <div
          className="hello-stage"
          ref={stage}
          data-reactions={mascot.touches}
          onClick={() => mascot.toggleMenu("stage")}
        >
          <Marmot
            pose={stagePose(
              mascot.reason,
              mascot.pose,
              briefing.mode === "first-run",
            )}
            size="stage"
            gaze={mascot.gaze}
            decorative
          />
          {menuOpen && (
            <MarmotMenu anchor="stage" id="marmot-menu-stage" trigger={stage} />
          )}
        </div>
      )}
      <h1 id="today-title" ref={title} tabIndex={-1}>
        {headline}
      </h1>
      {lead && <p className="hello-lead">{lead}</p>}
      {home && <AskBar variant="home" />}
    </header>
  );

  return (
    <div className="today" data-home={home || undefined}>
      <Thread head={head} />
    </div>
  );
}
