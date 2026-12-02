"use client";
import { useEffect } from "react";
import { Marmot, type Pose } from "@/components/marmot";
import { MarmotAvatar } from "@/components/marmot-avatar";
import { EntryCard, Exchange } from "@/components/agent/entry-card";
import { LiveReply } from "@/components/agent/reasoning-trail";
import { buildBriefing, type SuggestionAction } from "@/lib/briefing";
import { buildFeed } from "@/lib/feed";
import { label } from "@/lib/format";
import { useMascot } from "./mascot-context";
import { Result } from "./result";
import { useSurfaceFocus } from "./use-surface-focus";
import { useWorkspace } from "./workspace-provider";

const render = (value: unknown) => <Result value={value} />;

function ArrivalTime({ value }: { value: string }) {
  const at = new Date(value);
  if (Number.isNaN(at.getTime())) return null;
  return (
    <time dateTime={at.toISOString()}>
      {at.toLocaleString(undefined, {
        weekday: "short",
        hour: "numeric",
        minute: "2-digit",
      })}
    </time>
  );
}

/** The big marmot follows the same state as the sidebar, but presents when idle. */
function stagePose(reason: string, pose: Pose, firstRun: boolean): Pose {
  if (["listening", "research", "alert", "resting"].includes(reason))
    return pose;
  return firstRun ? "Welcome" : "Presenting";
}

export function Today() {
  const {
    agent,
    arrivals,
    jobsLive,
    portfolios,
    portfolio,
    datasets,
    strategies,
    openTool,
  } = useWorkspace();
  const mascot = useMascot();
  const title = useSurfaceFocus<HTMLHeadingElement>();
  const { refreshWatches, pendingReveal, clearReveal } = agent;
  const newestId = agent.entries.reduce((m, e) => Math.max(m, e.id), 0);
  // After you send a message, bring the reply being worked on into view; on a
  // phone it would otherwise sit below the whole briefing.
  useEffect(() => {
    if (!pendingReveal) return;
    let tries = 0;
    const timer = setInterval(() => {
      const target =
        document.querySelector<HTMLElement>(".streaming-reply") ??
        (tries > 8
          ? document.querySelector<HTMLElement>(".feed .exchange")
          : null);
      if (target || ++tries > 20) {
        clearInterval(timer);
        clearReveal();
        target?.scrollIntoView({ block: "center" });
      }
    }, 120);
    return () => clearInterval(timer);
  }, [pendingReveal, clearReveal]);
  // Watches are read fresh whenever Today opens or something new arrives.
  useEffect(() => {
    void refreshWatches();
  }, [refreshWatches, newestId]);

  const briefing = buildBriefing({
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
  const failedLoad = !agent.loaded && agent.error;
  const feed = buildFeed(agent.entries);
  const askedJobs = new Set(
    agent.entries.map((e) => e.meta.job_id).filter(Boolean),
  );
  const orphans = jobsLive.filter(
    (j) =>
      j.operation === "chat" &&
      ["running", "queued"].includes(j.status) &&
      !askedJobs.has(j.id),
  );
  const firstRun = briefing.mode === "first-run";
  const headline = failedLoad
    ? "I couldn’t load your timeline."
    : briefing.headline;
  const questionMark = headline.endsWith("?");

  function run(action: SuggestionAction) {
    if (action.kind === "tool") openTool(action.tool);
    else if (action.kind === "catch-up") void agent.catchUp();
    else void agent.retry(action.jobId);
  }
  function jump(id: number) {
    const card = document.getElementById("entry-" + id);
    if (!card) return;
    card.scrollIntoView({ block: "center" });
    card.focus({ preventScroll: true });
  }
  const today = new Date().toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
  });

  return (
    <div className="today">
      <section className="today-hero" aria-labelledby="today-title">
        <div className="today-hero-copy">
          <p className="eyebrow">TODAY · {today}</p>
          <h1 id="today-title" ref={title} tabIndex={-1}>
            {questionMark ? (
              <>
                {headline.slice(0, -1)}
                <span>?</span>
              </>
            ) : (
              headline
            )}
          </h1>
          <p className="today-lead">
            {failedLoad ? agent.error : briefing.lead}
          </p>
        </div>
        <div className="character-stage today-stage">
          <div className="ground-shadow" />
          <Marmot
            pose={stagePose(mascot.reason, mascot.pose, firstRun)}
            size="stage"
          />
        </div>
      </section>

      <section className="briefing" aria-label="Briefing">
        <div className="briefing-col">
          <h2>Since you were last here</h2>
          {briefing.mode === "loading" ? (
            <p className="quiet-note">Checking…</p>
          ) : briefing.arrivals.length ? (
            <>
              <ul className="arrival-list">
                {briefing.arrivals.map((a) => (
                  <li key={a.id}>
                    <button type="button" onClick={() => jump(a.id)}>
                      <span className="kind" data-kind={a.kind}>
                        {a.label}
                        {a.at && <ArrivalTime value={a.at} />}
                      </span>
                      <span className="title">{a.title}</span>
                    </button>
                  </li>
                ))}
              </ul>
              {briefing.moreArrivals > 0 && (
                <p className="quiet-note">
                  and {briefing.moreArrivals} earlier in the activity below.
                </p>
              )}
            </>
          ) : (
            <p className="quiet-note">
              {firstRun
                ? "Alerts, briefs and finished research will arrive here."
                : "Nothing new. I’ll say when something is."}
            </p>
          )}
        </div>

        <div className="briefing-col">
          <h2>Working on and watching</h2>
          {briefing.working.length === 0 && briefing.watching.length === 0 ? (
            <p className="quiet-note">
              {agent.watches === null
                ? "Checking…"
                : "Nothing is running and no market watches are set."}
            </p>
          ) : (
            <ul className="status-list">
              {briefing.working.map((w) => (
                <li key={w.id} className="working">
                  <div>
                    <strong>
                      {w.operation === "chat"
                        ? "Answering your question"
                        : label(w.operation)}
                    </strong>
                    <small>{w.message}</small>
                    <progress
                      max="1"
                      value={w.progress}
                      aria-label={label(w.operation) + " progress"}
                    />
                  </div>
                  <button type="button" onClick={() => void agent.cancel(w.id)}>
                    Stop
                  </button>
                </li>
              ))}
              {briefing.watching.map((w) => (
                <li key={w.id} data-stale={w.stale || undefined}>
                  <div>
                    <strong>
                      {w.symbol} <span>{w.rule}</span>
                    </strong>
                    <small>
                      {w.stale && <b aria-hidden="true">! </b>}
                      {w.status}
                    </small>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="briefing-col">
          <h2>Suggested next steps</h2>
          {briefing.suggestions.length ? (
            <ul className="suggestion-list">
              {briefing.suggestions.map((s) => (
                <li key={s.id}>
                  <button type="button" onClick={() => run(s.action)}>
                    <span>
                      <strong>{s.title}</strong>
                      <small>{s.reason}</small>
                    </span>
                    <span aria-hidden="true">↗</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="quiet-note">
              {briefing.mode === "loading"
                ? "Checking…"
                : "Nothing needs doing. Ask me anything, or open a tool."}
            </p>
          )}
        </div>
      </section>

      <section className="feed" aria-labelledby="feed-title">
        <div className="feed-head">
          <h2 id="feed-title">Activity</h2>
          <p>Newest first. Everything is recorded in one timeline.</p>
        </div>
        {orphans.map((job) => (
          <LiveReply
            key={job.id}
            job={job}
            onStop={(id) => void agent.cancel(id)}
          />
        ))}
        {!agent.loaded && !agent.error && (
          <p className="quiet-note" role="status">
            Loading your timeline…
          </p>
        )}
        {agent.loaded && feed.length === 0 && (
          <div className="empty-note">
            <MarmotAvatar size="lg" />
            <p>
              Nothing here yet. When I post an alert, a closing brief or a
              finished piece of research, it lands here with the steps behind
              it.
            </p>
          </div>
        )}
        {feed.map((item) =>
          item.kind === "exchange" ? (
            <Exchange
              key={"x" + item.question.id}
              question={item.question}
              answer={item.answer}
              job={jobsLive.find((j) => j.id === item.question.meta.job_id)}
              render={render}
              open={openTool}
              onStop={(id) => void agent.cancel(id)}
              onRetry={(id) => void agent.retry(id)}
            />
          ) : (
            <EntryCard
              key={item.entry.id}
              entry={item.entry}
              render={render}
              open={openTool}
            />
          ),
        )}
        {agent.hasEarlier && (
          <button
            type="button"
            className="history-link"
            onClick={() => void agent.loadEarlier()}
          >
            Load earlier messages
          </button>
        )}
      </section>
    </div>
  );
}
