"use client";
import { buildBriefing, type SuggestionAction } from "@/lib/briefing";
import { useWorkspace } from "./workspace-provider";

/**
 * What the marmot has for you right now, derived from the workspace's real
 * records. Today shows it as the briefing; the marmot's menu offers the same
 * suggestions, so the two never disagree.
 */
export function useBriefing() {
  const {
    agent,
    arrivals,
    jobsLive,
    portfolios,
    portfolio,
    datasets,
    strategies,
  } = useWorkspace();
  return buildBriefing({
    entries: agent.entries,
    loaded: agent.loaded && arrivals.loaded,
    arrived: arrivals.arrived,
    arrivedCount: arrivals.count,
    jobs: jobsLive,
    watches: agent.watches,
    portfolios: portfolios.length,
    holdings: Object.keys(portfolio?.balance.holdings || {}).length,
    datasets: datasets.length,
    strategies: strategies.length,
  });
}

/** Carries out what a suggestion proposes. */
export function useSuggestionRunner() {
  const { agent, openTool } = useWorkspace();
  return function run(action: SuggestionAction) {
    if (action.kind === "tool") openTool(action.tool);
    else if (action.kind === "catch-up") void agent.catchUp();
    else void agent.retry(action.jobId);
  };
}

/**
 * True on Today while the conversation is still empty: the message box then
 * sits under the greeting instead of at the bottom of the screen.
 */
export function useHomeScreen() {
  const { agent, surface } = useWorkspace();
  return surface === "today" && agent.loaded && agent.entries.length === 0;
}
