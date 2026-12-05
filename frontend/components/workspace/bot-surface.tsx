"use client";
import { useState, type FormEvent } from "react";
import { MarmotAvatar } from "@/components/marmot-avatar";
import { record, rows, type Json, type RecordData } from "@/lib/client";
import { label, number, text } from "@/lib/format";
import { useSurfaceFocus } from "./use-surface-focus";
import { useWorkspace } from "./workspace-provider";

/**
 * The paper-trading bot: an operational view over the saved `paper` accounts.
 * It keeps no ledger of its own. Every figure is read from what the API
 * recorded (`account.state`, `account.state.risk`, `account.state.decisions`)
 * and every button calls an existing paper-account endpoint. Trading is
 * virtual.
 */
export function BotSurface() {
  const { papers } = useWorkspace();
  const title = useSurfaceFocus<HTMLHeadingElement>();
  const empty = papers.length === 0;
  return (
    <div className="bot-surface">
      <header className="surface-head">
        <h1 ref={title} tabIndex={-1}>
          Bot
        </h1>
        <p className="bot-virtual">Virtual paper trading only</p>
      </header>

      {empty ? (
        <>
          <EmptyBot />
          <section className="bot-block" aria-labelledby="bot-new-title">
            <h2 id="bot-new-title">New paper bot</h2>
            <NewBotForm />
          </section>
        </>
      ) : (
        <>
          <section className="bot-list" aria-label="Paper bots">
            {papers.map((account) => (
              <BotCard key={account.id} account={account} />
            ))}
          </section>
          <details className="bot-block bot-new">
            <summary>New paper bot</summary>
            <NewBotForm />
          </details>
        </>
      )}
    </div>
  );
}

function EmptyBot() {
  const { datasets, strategies, openTool } = useWorkspace();
  const missing = !datasets.length || !strategies.length;
  return (
    <section className="bot-block bot-empty" aria-labelledby="bot-empty-title">
      <MarmotAvatar size="lg" />
      <div>
        <h2 id="bot-empty-title">No paper bots yet</h2>
        <p>
          A paper bot runs a saved strategy on your saved market history, bar by
          bar and deterministically. Every order passes a hard risk gate first,
          and no real money moves.
        </p>
        {missing && (
          <div className="bot-links">
            {!datasets.length && (
              <button type="button" onClick={() => openTool("market-import")}>
                Market data
              </button>
            )}
            {!strategies.length && (
              <button type="button" onClick={() => openTool("strategy-create")}>
                Strategies
              </button>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

/** Risk gate inputs, shown as percentages and sent as fractions (`RiskPolicy`). */
const riskFields = [
  { key: "max_weight", title: "Max position (% of equity)", value: 50, min: 1, max: 100 },
  { key: "d_reduce", title: "Drawdown to reduce (%)", value: 5, min: 0.1, max: 99 },
  { key: "d_halt", title: "Drawdown to halt (%)", value: 10, min: 0.2, max: 99.9 },
  { key: "daily_loss_limit", title: "Daily loss limit (%)", value: 3, min: 0.1, max: 99 },
  { key: "rebalance_band", title: "No-trade drift band (%)", value: 2, min: 0, max: 50 },
] as const;

function NewBotForm() {
  const { datasets, strategies, busy, submit, openTool } = useWorkspace();
  const [mode, setMode] = useState<"replay" | "forward">("replay");
  const [formError, setFormError] = useState<string | null>(null);
  const ready = datasets.length > 0 && strategies.length > 0;

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const value = (key: string) => String(data.get(key) ?? "").trim();
    // A blank risk field is left out, so the server's RiskPolicy default applies.
    const policy: Record<string, number> = {};
    for (const field of riskFields) {
      const raw = value(field.key);
      if (raw !== "") policy[field.key] = Number(raw) / 100;
    }
    const reduce = policy.d_reduce ?? 0.05;
    const halt = policy.d_halt ?? 0.1;
    if (reduce >= halt) {
      setFormError("Drawdown to reduce must be smaller than drawdown to halt.");
      return;
    }
    setFormError(null);
    void submit("paper-accounts", {
      name: value("name"),
      mode,
      feed: value("feed") || "yahoo",
      config: {
        dataset_id: value("dataset_id"),
        strategy_id: value("strategy_id"),
        capital: Number(value("capital")),
        risk_policy: policy,
      },
      risk_policy: policy,
    });
  }

  return (
    <form className="bot-form" onSubmit={create}>
      <div className="form-grid">
        <label className="field">
          <span>Name</span>
          <input
            name="name"
            defaultValue="Paper bot"
            required
            maxLength={120}
          />
        </label>
        <label className="field">
          <span>Strategy</span>
          <select name="strategy_id" required disabled={!strategies.length}>
            {strategies.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name + " · " + label(s.type)}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>Market history</span>
          <select name="dataset_id" required disabled={!datasets.length}>
            {datasets.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>Mode</span>
          <select
            name="mode"
            value={mode}
            onChange={(e) => setMode(e.target.value as "replay" | "forward")}
          >
            <option value="replay">Replay</option>
            <option value="forward">Forward</option>
          </select>
        </label>
        {mode === "forward" && (
          <label className="field">
            <span>Feed</span>
            <select name="feed" defaultValue="yahoo">
              <option value="yahoo">Yahoo</option>
              <option value="alpaca">Alpaca</option>
            </select>
          </label>
        )}
        <label className="field">
          <span>Starting capital (USD)</span>
          <input
            name="capital"
            type="number"
            min={1}
            step="any"
            defaultValue={100000}
            required
          />
        </label>
      </div>
      <div className="bot-links">
        <button type="button" onClick={() => openTool("strategy-create")}>
          Create strategy
        </button>
        <button type="button" onClick={() => openTool("market-import")}>
          Import market data
        </button>
      </div>
      <fieldset className="bot-risk">
        <legend>Risk gate</legend>
        <div className="form-grid">
          {riskFields.map((field) => (
            <label className="field" key={field.key}>
              <span>{field.title}</span>
              <input
                name={field.key}
                type="number"
                min={field.min}
                max={field.max}
                step="any"
                defaultValue={field.value}
              />
            </label>
          ))}
        </div>
      </fieldset>
      {formError && (
        <p className="bot-hint" role="alert">
          {formError}
        </p>
      )}
      {mode === "forward" && (
        <p className="bot-hint">
          Forward bots need raw provider history, not a fixture.
        </p>
      )}
      <button className="primary" disabled={busy || !ready}>
        Create paper bot
      </button>
      {!ready && (
        <p className="bot-hint">
          A bot needs a saved strategy and market history first.
        </p>
      )}
    </form>
  );
}

const usd = (value: number) =>
  new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 2,
  }).format(value);
const percent = (value: number) => (value * 100).toFixed(2) + "%";

const statusNames: Record<string, string> = {
  created: "Created",
  running: "Running",
  paused: "Paused",
  stopped: "Stopped",
};
const breakerNames: Record<string, string> = {
  normal: "Normal",
  reduce: "Reduced",
  halt: "Halted",
};

function when(value: Json | undefined) {
  const raw = text(value);
  const date = new Date(raw);
  return raw && !Number.isNaN(date.getTime())
    ? date.toISOString().slice(0, 16).replace("T", " ") + " UTC"
    : raw;
}

/** A short name for a recorded risk decision (`risk_gate.py`). */
function eventName(decision: Record<string, Json>) {
  const action = text(decision.action);
  switch (action) {
    case "transition":
      return (
        "Breaker " +
        (breakerNames[text(decision.from)] ?? text(decision.from)) +
        " → " +
        (breakerNames[text(decision.to)] ?? text(decision.to))
      );
    case "cancel_buys":
      return "Buys cancelled (" + number(decision.count) + ")";
    case "flatten":
      return "Moved to cash";
    case "gate_modified":
      return "Target adjusted";
    case "gate_skip":
      return "Trade skipped";
    case "stale_block":
      return "Blocked: stale data";
    case "reset_breaker":
      return "Breaker reset";
    default:
      return label(action || text(decision.stage) || "decision");
  }
}

function BotCard({ account }: { account: RecordData }) {
  const { strategies, busy, submit, active } = useWorkspace();
  const id = account.id;
  const config = record(account.config);
  const state = record(account.state);
  const risk = record(state.risk);
  const hasPolicy = Boolean(account.risk_policy || config.risk_policy);
  const status = text(account.status);
  const mode = text(account.mode) === "forward" ? "forward" : "replay";
  const stale = account.stale === true;
  const strategy = strategies.find((s) => s.id === text(config.strategy_id));
  const breaker = text(risk.breaker_state) || "normal";

  const curve = rows(state.equity);
  const equity =
    typeof risk.equity === "number"
      ? risk.equity
      : curve.length
        ? number(curve[curve.length - 1].equity)
        : number(state.cash);
  const reportingPeak = number(risk.reporting_hwm);
  const lifetime =
    reportingPeak > 0 ? Math.max(0, 1 - equity / reportingPeak) : null;
  const breakerDrawdown =
    typeof risk.drawdown === "number" ? risk.drawdown : null;
  const positions = Object.values(record(state.holdings)).filter(
    (q) => Math.abs(number(q)) > 1e-9,
  ).length;
  const fills = rows(state.fills).length;
  const decisions = rows(state.decisions)
    .map((d) => record(d))
    .reverse();
  const working = active.some(
    (job) =>
      (job.operation === "paper_step" || job.operation === "paper_poll") &&
      record(job.arguments).paper_id === id,
  );

  const control = (action: "start" | "pause" | "resume" | "stop") =>
    void submit("paper-accounts/" + id + "/control", { action });
  const heading = "bot-" + id;
  const hint = "bot-hint-" + id;

  return (
    <article className="bot-card" aria-labelledby={heading}>
      <div className="bot-card-head">
        <div>
          <h2 id={heading}>{text(account.name) || "Paper bot"}</h2>
          <p className="bot-sub">
            {strategy
              ? strategy.name + " · " + label(strategy.type)
              : "Strategy unavailable"}
            {" · "}
            {mode === "forward"
              ? "Forward (" + label(text(account.feed) || "feed") + ")"
              : "Replay"}
          </p>
        </div>
        <ul className="bot-pills" aria-label="Bot state">
          <li className={"bot-pill status-" + status}>
            {statusNames[status] ?? label(status)}
          </li>
          <li className={"bot-pill breaker-" + (hasPolicy ? breaker : "none")}>
            {hasPolicy
              ? "Breaker: " + (breakerNames[breaker] ?? label(breaker))
              : "No risk gate"}
          </li>
          {stale && <li className="bot-pill stale">Stale feed</li>}
        </ul>
      </div>

      <dl className="bot-metrics">
        <div>
          <dt>Equity</dt>
          <dd>{usd(equity)}</dd>
        </div>
        <div>
          <dt>Cash</dt>
          <dd>{usd(number(state.cash))}</dd>
        </div>
        <div>
          <dt>Bars processed</dt>
          <dd>{number(state.steps)}</dd>
        </div>
        <div>
          <dt>Lifetime drawdown</dt>
          <dd>{lifetime === null ? "—" : percent(lifetime)}</dd>
        </div>
        <div>
          <dt>Breaker drawdown</dt>
          <dd>{breakerDrawdown === null ? "—" : percent(breakerDrawdown)}</dd>
        </div>
        <div>
          <dt>Open positions</dt>
          <dd>{positions}</dd>
        </div>
        <div>
          <dt>Fills</dt>
          <dd>{fills}</dd>
        </div>
      </dl>

      <p className="bot-last">
        Last bar: {when(account.last_feed_timestamp) || "none yet"}
        {working && (
          <span role="status">
            {mode === "replay" ? " · Replaying bars…" : " · Polling…"}
          </span>
        )}
      </p>

      <div className="bot-actions">
        {status === "created" && (
          <button
            type="button"
            className="primary"
            disabled={busy}
            onClick={() => control("start")}
          >
            Start
          </button>
        )}
        {status === "running" && mode === "replay" && (
          <button
            type="button"
            className="primary"
            disabled={busy || working}
            onClick={() =>
              void submit("paper-accounts/" + id + "/step", { bars: 5 })
            }
          >
            Step 5 bars
          </button>
        )}
        {status === "running" && mode === "forward" && (
          <button
            type="button"
            className="primary"
            disabled={busy || working}
            onClick={() => void submit("paper-accounts/" + id + "/poll", {})}
          >
            Poll now
          </button>
        )}
        {status === "running" && (
          <button
            type="button"
            disabled={busy}
            onClick={() => control("pause")}
          >
            Pause
          </button>
        )}
        {status === "paused" && (
          <button
            type="button"
            disabled={busy}
            onClick={() => control("resume")}
          >
            Resume
          </button>
        )}
        {status !== "stopped" && (
          <button type="button" disabled={busy} onClick={() => control("stop")}>
            Stop
          </button>
        )}
        {hasPolicy && breaker === "halt" && (
          <button
            type="button"
            disabled={busy || stale}
            aria-describedby={stale ? hint : undefined}
            onClick={() =>
              void submit("paper-accounts/" + id + "/reset-breaker", {})
            }
          >
            Reset breaker
          </button>
        )}
      </div>
      {hasPolicy && breaker === "halt" && stale && (
        <p className="bot-hint" id={hint}>
          The feed is stale. Poll fresh bars before resetting the breaker.
        </p>
      )}

      <details className="bot-trace">
        <summary>
          Decision trace{" "}
          <span className="bot-count">
            {decisions.length}
            <span className="sr-only">
              {decisions.length === 1 ? " decision" : " decisions"}
            </span>
          </span>
        </summary>
        {decisions.length ? (
          <ol className="bot-trace-list">
            {decisions.map((d, index) => {
              const state = text(d.breaker_state) || text(d.to);
              return (
                <li key={decisions.length - index}>
                  <div className="bot-trace-top">
                    <strong>{eventName(d)}</strong>
                    <time dateTime={text(d.timestamp)}>
                      {when(d.timestamp)}
                    </time>
                  </div>
                  {text(d.reason) && <p>{text(d.reason)}</p>}
                  {state && (
                    <p className="bot-trace-state">
                      Breaker: {breakerNames[state] ?? label(state)}
                    </p>
                  )}
                </li>
              );
            })}
          </ol>
        ) : (
          <p className="bot-trace-empty">No risk interventions recorded yet</p>
        )}
      </details>
    </article>
  );
}
