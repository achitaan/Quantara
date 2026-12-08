"use client";
import {
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import { MarmotAvatar } from "@/components/marmot-avatar";
import type { components } from "@/lib/api-types";
import { api, record, rows, type Json, type RecordData } from "@/lib/client";
import { label, number, text } from "@/lib/format";
import {
  AllocationBar,
  BaselineComparisonChart,
  BotEquityChart,
  type BaselineRow,
  type ChartDecision,
  type ChartFill,
  type CurvePoint,
  type MarketBar,
  type Slice,
} from "./bot-charts";
import { BrokerPanel } from "./broker-panel";

type DatasetView = components["schemas"]["DatasetView"];

/**
 * Saved market bars per dataset, shared by every card and re-render so each
 * history is requested once. A failed request resolves to null (the chart then
 * draws without prices) and is forgotten, so a later mount can try again.
 */
const barCache = new Map<string, Promise<MarketBar[] | null>>();
function loadBars(key: string, datasetId: string) {
  let pending = barCache.get(key);
  if (!pending) {
    pending = api<DatasetView>("market/" + encodeURIComponent(datasetId))
      .then((dataset) =>
        (Array.isArray(dataset?.bars) ? dataset.bars : []).filter(
          (bar) =>
            typeof bar.timestamp === "string" &&
            typeof bar.symbol === "string" &&
            Number.isFinite(bar.close),
        ),
      )
      .catch(() => {
        barCache.delete(key);
        return null;
      });
    barCache.set(key, pending);
  }
  return pending;
}

/** The dataset's bars, or null while loading or when unavailable. */
function useDatasetBars(datasetId: string, key: string) {
  const [bars, setBars] = useState<MarketBar[] | null>(null);
  useEffect(() => {
    if (!datasetId) return;
    let live = true;
    void loadBars(key, datasetId).then((loaded) => {
      if (live && loaded) setBars(loaded);
    });
    return () => {
      live = false;
    };
  }, [datasetId, key]);
  return bars;
}
import { useSurfaceFocus } from "./use-surface-focus";
import { useWorkspace } from "./workspace-provider";

/**
 * The paper-trading bot: an operational view over the saved `paper` accounts.
 * It keeps no ledger of its own. Every figure is read from what the API
 * recorded (`account.state`, `account.state.risk`, `account.state.decisions`,
 * `account.supervisor_verdicts`, `bot_eval` reports) and every button calls an
 * existing endpoint. Trading is virtual.
 */
export function BotSurface() {
  const { papers } = useWorkspace();
  const title = useSurfaceFocus<HTMLHeadingElement>();
  const empty = papers.length === 0;
  const [filter, setFilter] = useState<BotFilterId>("all");
  const active = papers.filter((p) => ACTIVE.includes(text(p.status)));
  const counts = {
    all: papers.length,
    active: active.length,
    stopped: papers.length - active.length,
  };
  const shown =
    filter === "all"
      ? papers
      : papers.filter(
          (p) => ACTIVE.includes(text(p.status)) === (filter === "active"),
        );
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
          <BotFilter value={filter} onChange={setFilter} counts={counts} />
          <section className="bot-list" aria-label="Paper bots">
            {shown.map((account) => (
              <div className="bot-item" key={account.id}>
                <BotCard account={account} />
                {text(account.status) !== "running" && (
                  <RemoveBot account={account} />
                )}
              </div>
            ))}
            {!shown.length && (
              <p className="bot-callout">No bots match this filter.</p>
            )}
          </section>
          <details className="bot-block bot-new">
            <summary>New paper bot</summary>
            <NewBotForm />
          </details>
        </>
      )}
      <BrokerPanel />
    </div>
  );
}

const ACTIVE = ["created", "running", "paused"];
type BotFilterId = "all" | "active" | "stopped";

/** Status filter above the bot list; "All" is the default. */
function BotFilter({
  value,
  onChange,
  counts,
}: {
  value: BotFilterId;
  onChange: (value: BotFilterId) => void;
  counts: Record<BotFilterId, number>;
}) {
  const choices: { id: BotFilterId; title: string }[] = [
    { id: "all", title: "All" },
    { id: "active", title: "Active" },
    { id: "stopped", title: "Stopped" },
  ];
  return (
    <div className="bot-segment bot-filter" role="radiogroup" aria-label="Filter bots">
      {choices.map((choice) => (
        <button
          key={choice.id}
          type="button"
          role="radio"
          aria-checked={value === choice.id}
          onClick={() => onChange(choice.id)}
        >
          {choice.title} ({counts[choice.id]})
        </button>
      ))}
    </div>
  );
}

/**
 * Removes a bot that is not running, after an inline confirmation. It sits
 * outside the card, so the card keeps its own lifecycle buttons only.
 */
function RemoveBot({ account }: { account: RecordData }) {
  const { refresh } = useWorkspace();
  const [confirming, setConfirming] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const name = text(account.name) || "Paper bot";

  useEffect(() => {
    if (confirming) cancel.current?.focus();
  }, [confirming]);

  async function remove() {
    setRemoving(true);
    setError(null);
    try {
      await api("paper-accounts/" + account.id, undefined, "DELETE");
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "The bot could not be removed.");
      setRemoving(false);
    }
  }

  return (
    <div className="bot-manage">
      {confirming ? (
        <div role="group" aria-label={"Remove " + name} className="bot-manage-row">
          <span>
            Remove “{name}” and its simulated history? This cannot be undone.
          </span>
          <button type="button" disabled={removing} onClick={() => void remove()}>
            Confirm remove
          </button>
          <button
            type="button"
            ref={cancel}
            disabled={removing}
            onClick={() => {
              setConfirming(false);
              setError(null);
            }}
          >
            Cancel
          </button>
        </div>
      ) : (
        <button
          type="button"
          aria-label="Remove bot"
          title={"Remove " + name}
          onClick={() => setConfirming(true)}
        >
          Remove
        </button>
      )}
      {error && (
        <p className="bot-hint" role="alert">
          {error}
        </p>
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
  { key: "max_weight", title: "Max position (% of equity)", min: 1, max: 100 },
  { key: "d_reduce", title: "Drawdown to reduce (%)", min: 0.1, max: 99 },
  { key: "d_halt", title: "Drawdown to halt (%)", min: 0.2, max: 99.9 },
  { key: "daily_loss_limit", title: "Daily loss limit (%)", min: 0.1, max: 99 },
  { key: "rebalance_band", title: "No-trade drift band (%)", min: 0, max: 50 },
] as const;

/** Ready-made risk gate settings (percent), tested in the backtest studies. */
const riskPresets = [
  {
    id: "balanced",
    name: "Balanced",
    values: { max_weight: "50", d_reduce: "10", d_halt: "20", daily_loss_limit: "5", rebalance_band: "2" },
  },
  {
    id: "band",
    name: "Band only",
    values: { max_weight: "50", d_reduce: "40", d_halt: "60", daily_loss_limit: "25", rebalance_band: "2" },
  },
  {
    id: "tight",
    name: "Tight",
    values: { max_weight: "50", d_reduce: "5", d_halt: "10", daily_loss_limit: "3", rebalance_band: "2" },
  },
] as const;

function NewBotForm() {
  const { datasets, strategies, busy, submit, openTool } = useWorkspace();
  const [mode, setMode] = useState<"replay" | "forward">("replay");
  const [formError, setFormError] = useState<string | null>(null);
  const [riskValues, setRiskValues] = useState<Record<string, string>>({
    ...riskPresets[0].values,
  });
  const activePreset = riskPresets.find((preset) =>
    riskFields.every(
      (field) =>
        riskValues[field.key].trim() !== "" &&
        Number(riskValues[field.key]) === Number(preset.values[field.key]),
    ),
  );
  const ready = datasets.length > 0 && strategies.length > 0;

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const value = (key: string) => String(data.get(key) ?? "").trim();
    // A blank risk field is left out, so the server's RiskPolicy default applies.
    const policy: Record<string, number> = {};
    for (const field of riskFields) {
      const raw = riskValues[field.key].trim();
      if (raw !== "") policy[field.key] = Number(raw) / 100;
    }
    const reduce = policy.d_reduce ?? 0.05;
    const halt = policy.d_halt ?? 0.1;
    if (reduce >= halt) {
      setFormError("Drawdown to reduce must be smaller than drawdown to halt.");
      return;
    }
    setFormError(null);
    // Idle cash yield is sent only when set, so plain accounts stay as before.
    const yieldPercent = Number(value("cash_yield"));
    const config: Record<string, unknown> = {
      dataset_id: value("dataset_id"),
      strategy_id: value("strategy_id"),
      capital: Number(value("capital")),
      risk_policy: policy,
    };
    if (Number.isFinite(yieldPercent) && yieldPercent > 0)
      config.cash_yield = yieldPercent / 100;
    void submit("paper-accounts", {
      name: value("name"),
      mode,
      feed: value("feed") || "yahoo",
      config,
      risk_policy: policy,
      // Plain bots omit the supervisor; opting in starts it in shadow mode.
      ...(data.get("supervisor") !== null
        ? { supervisor_policy: { enabled: true, mode: "shadow" } }
        : {}),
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
                {mode === "forward" && d.fixture ? " (synthetic — replay only)" : ""}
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
        {mode === "forward" && (
          <button type="button" onClick={() => openTool("market-fetch")}>
            Fetch real Yahoo data
          </button>
        )}
      </div>
      <fieldset className="bot-risk">
        <legend>Risk gate</legend>
        <div className="bot-segment" role="radiogroup" aria-label="Risk gate preset">
          {riskPresets.map((preset) => (
            <button
              key={preset.id}
              type="button"
              role="radio"
              aria-checked={activePreset?.id === preset.id}
              onClick={() => setRiskValues({ ...preset.values })}
            >
              {preset.name}
            </button>
          ))}
        </div>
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
                value={riskValues[field.key]}
                onChange={(e) =>
                  setRiskValues((current) => ({
                    ...current,
                    [field.key]: e.target.value,
                  }))
                }
              />
            </label>
          ))}
        </div>
      </fieldset>
      <label className="bot-check bot-supervisor">
        <input type="checkbox" name="supervisor" />
        <span>Enable Qwen supervisor (shadow)</span>
      </label>
      <label className="field bot-yield">
        <span>Idle cash yield (% / yr)</span>
        <input
          name="cash_yield"
          type="number"
          min={0}
          max={25}
          step="any"
          defaultValue={0}
        />
      </label>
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
const sign = (value: number) => (value > 0 ? "+" : value < 0 ? "−" : "");
const signedPercent = (value: number) =>
  sign(value) + Math.abs(value * 100).toFixed(2) + "%";
const signedUsd = (value: number) => sign(value) + usd(Math.abs(value));
const quantity = (value: number) =>
  new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 }).format(value);
const finite = (value: Json | undefined) =>
  typeof value === "number" && Number.isFinite(value) ? value : null;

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
    case "kill_switch_block":
      return "Blocked new buys (kill switch)";
    default:
      return label(action || text(decision.stage) || "decision");
  }
}

const OPEN = ["pending", "partial"];
/** "Bought 52.31 AAPL at $189.40", from one recorded fill. */
const fillText = (fill: Record<string, Json>) =>
  (text(fill.side) === "sell" ? "Sold " : "Bought ") +
  quantity(number(fill.quantity)) +
  " " +
  text(fill.symbol) +
  " at " +
  usd(number(fill.price));
/** "Buy 40 AAPL", from one recorded open order. */
const orderText = (order: Record<string, Json>) =>
  (text(order.side) === "sell" ? "Sell " : "Buy ") +
  quantity(
    typeof order.remaining === "number"
      ? order.remaining
      : number(order.quantity),
  ) +
  " " +
  text(order.symbol);

/** What the bot is doing right now, in words, from recorded fields only. */
function story(facts: {
  status: string;
  steps: number;
  halted: boolean;
  flatten: boolean;
  breakerDrawdown: number | null;
  equity: number;
  cash: number;
  capital: number | null;
  positions: number;
  lastFill: Record<string, Json> | undefined;
  queued: Record<string, Json>[];
}) {
  if (facts.status === "created")
    return "Ready to run. Click Start, then step bars to watch it trade.";
  if (facts.halted)
    return (
      "Circuit breaker halted at -" +
      percent(facts.breakerDrawdown ?? 0) +
      " drawdown — " +
      (facts.flatten ? "moved to cash" : "new buys are blocked") +
      ". Review the trace and click Reset breaker when ready."
    );
  if (facts.status === "running" && facts.steps === 0)
    return "Running — step bars below to replay market history and plot its equity curve.";
  const parts: string[] = [];
  if (facts.status === "paused") parts.push("Paused.");
  if (facts.status === "stopped") parts.push("Stopped.");
  if (facts.equity > 0) {
    const invested = Math.max(0, Math.min(1, (facts.equity - facts.cash) / facts.equity));
    parts.push(
      percent(invested) + " invested, " + percent(1 - invested) + " in cash.",
    );
  }
  if (facts.capital && facts.capital > 0)
    parts.push(
      signedPercent(facts.equity / facts.capital - 1) +
        " (" +
        signedUsd(facts.equity - facts.capital) +
        ") vs " +
        usd(facts.capital) +
        " starting capital.",
    );
  parts.push(
    facts.positions +
      (facts.positions === 1 ? " open position." : " open positions."),
  );
  if (facts.lastFill) parts.push("Last trade: " + fillText(facts.lastFill) + ".");
  else parts.push("No trades yet.");
  if (facts.queued.length)
    parts.push(
      "Queued for next open: " +
        facts.queued.slice(0, 3).map(orderText).join(", ") +
        (facts.queued.length > 3
          ? " and " + (facts.queued.length - 3) + " more"
          : "") +
        ".",
    );
  return parts.join(" ");
}

const views = [
  { id: "live", title: "Live & charts" },
  { id: "baselines", title: "Baselines" },
  { id: "supervisor", title: "Supervisor" },
] as const;
type View = (typeof views)[number]["id"];

function ViewTabs({
  base,
  value,
  onChange,
}: {
  base: string;
  value: View;
  onChange: (view: View) => void;
}) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  function key(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const last = views.length - 1;
    const next =
      event.key === "ArrowRight"
        ? (index + 1) % views.length
        : event.key === "ArrowLeft"
          ? (index + last) % views.length
          : event.key === "Home"
            ? 0
            : event.key === "End"
              ? last
              : -1;
    if (next < 0) return;
    event.preventDefault();
    onChange(views[next].id);
    refs.current[next]?.focus();
  }
  return (
    <div className="bot-tabs" role="tablist" aria-label="Bot views">
      {views.map((view, index) => (
        <button
          key={view.id}
          ref={(node) => {
            refs.current[index] = node;
          }}
          type="button"
          role="tab"
          id={base + "-tab-" + view.id}
          aria-controls={base + "-panel"}
          aria-selected={value === view.id}
          tabIndex={value === view.id ? 0 : -1}
          onClick={() => onChange(view.id)}
          onKeyDown={(event) => key(event, index)}
        >
          {view.title}
        </button>
      ))}
    </div>
  );
}

function BotCard({ account }: { account: RecordData }) {
  const { strategies, busy, submit, active } = useWorkspace();
  const [view, setView] = useState<View>("live");
  const id = account.id;
  const config = record(account.config);
  const state = record(account.state);
  const risk = record(state.risk);
  const policy = record(account.risk_policy ?? config.risk_policy);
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
  const cash = number(state.cash);
  const reportingPeak = number(risk.reporting_hwm);
  const lifetime =
    reportingPeak > 0 ? Math.max(0, 1 - equity / reportingPeak) : null;
  const breakerDrawdown =
    typeof risk.drawdown === "number" ? risk.drawdown : null;
  const holdings = Object.entries(record(state.holdings)).filter(
    ([, q]) => Math.abs(number(q)) > 1e-9,
  );
  const positions = holdings.length;
  const fillRows = rows(state.fills).map((f) => record(f));
  const fills = fillRows.length;
  const queued = rows(state.orders)
    .map((o) => record(o))
    .filter((o) => OPEN.includes(text(o.status)));
  const recordedDecisions = rows(state.decisions).map((d) => record(d));
  const decisions = [...recordedDecisions].reverse();
  const working = active.some(
    (job) =>
      (job.operation === "paper_step" || job.operation === "paper_poll") &&
      record(job.arguments).paper_id === id,
  );
  const capital = finite(config.capital);
  const halted = hasPolicy && breaker === "halt";
  // The operator kill switch, as the server recorded it on the account.
  const killSwitch = Boolean(account.kill_switch);
  const killReason = text(account.kill_switch_reason);

  // Each held symbol at its recorded mark; the last fill price stands in only
  // when no mark was recorded for it.
  const marks = record(state.marks);
  const slices: Slice[] = holdings.map(([symbol, q]) => {
    const shares = number(q);
    const mark = finite(marks[symbol]);
    if (mark !== null) return { symbol, shares, value: shares * mark };
    const last = [...fillRows].reverse().find((f) => text(f.symbol) === symbol);
    return last
      ? { symbol, shares, value: shares * number(last.price), estimated: true }
      : { symbol, shares, value: null };
  });
  const chartCurve: CurvePoint[] = curve.map((p) => ({
    timestamp: text(p.timestamp),
    equity: number(p.equity),
    cash: number(p.cash),
  }));
  const chartFills: ChartFill[] = fillRows.map((f) => ({
    timestamp: text(f.timestamp),
    symbol: text(f.symbol),
    side: text(f.side) === "sell" ? "sell" : "buy",
    quantity: number(f.quantity),
    price: number(f.price),
    cost: number(f.commission) + number(f.slippage_cost),
  }));
  const chartDecisions: ChartDecision[] = recordedDecisions.map((d) => ({
    timestamp: text(d.timestamp),
    action: text(d.action),
    from: text(d.from),
    to: text(d.to),
    label: eventName(d) + (text(d.reason) ? ": " + text(d.reason) : ""),
    breakerHwm: finite(d.breaker_hwm) ?? undefined,
    barTimestamp: text(d.bar_timestamp) || undefined,
  }));
  // Forward bots add bars to their history, so a new feed bar reloads it.
  const datasetId = text(config.dataset_id);
  const bars = useDatasetBars(
    datasetId,
    datasetId + (mode === "forward" ? "@" + text(account.last_feed_timestamp) : ""),
  );
  const tradedSymbols = [
    ...new Set([
      ...(strategy?.symbols ?? Object.keys(record(state.holdings))),
      ...chartFills.map((f) => f.symbol),
    ]),
  ];
  const recent = fillRows.slice(-6).reverse();

  const control = (action: "start" | "pause" | "resume" | "stop") =>
    void submit("paper-accounts/" + id + "/control", { action });
  const step = (bars: number) =>
    void submit("paper-accounts/" + id + "/step", { bars });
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
          {killSwitch && <li className="bot-pill breaker-halt">Kill switch on</li>}
        </ul>
      </div>

      <p className={"bot-story" + (halted || killSwitch ? " halted" : "")}>
        {killSwitch &&
          "Kill switch is active — new buys are blocked while sells remain allowed." +
            (killReason ? " Reason: " + killReason.replace(/\.$/, "") + "." : "") +
            " "}
        {story({
          status,
          steps: number(state.steps),
          halted,
          flatten: policy.flatten_on_halt !== false,
          breakerDrawdown,
          equity,
          cash,
          capital,
          positions,
          lastFill: fillRows.at(-1),
          queued,
        })}
      </p>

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
          <>
            <button
              type="button"
              className="primary"
              disabled={busy || working}
              onClick={() => step(5)}
            >
              Step 5 bars
            </button>
            <button
              type="button"
              disabled={busy || working}
              onClick={() => step(25)}
            >
              Step 25 bars
            </button>
          </>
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
        {status !== "stopped" && (
          <button
            type="button"
            disabled={busy}
            onClick={() =>
              void submit(
                "paper-accounts/" + id + "/kill-switch",
                killSwitch
                  ? { active: false, reason: "Operator released kill switch" }
                  : { active: true, reason: "Operator kill switch" },
              )
            }
          >
            {killSwitch ? "Release kill switch" : "Kill switch"}
          </button>
        )}
        {halted && (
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
      {halted && stale && (
        <p className="bot-hint" id={hint}>
          The feed is stale. Poll fresh bars before resetting the breaker.
        </p>
      )}

      <ViewTabs base={heading} value={view} onChange={setView} />
      <div
        className="bot-view"
        role="tabpanel"
        id={heading + "-panel"}
        aria-labelledby={heading + "-tab-" + view}
      >
        {view === "live" && (
          <>
            <section
              className="bot-section"
              aria-labelledby={heading + "-chart"}
            >
              <h3 id={heading + "-chart"}>Performance, drawdown and exposure</h3>
              <BotEquityChart
                curve={chartCurve}
                fills={chartFills}
                decisions={chartDecisions}
                breakerNow={hasPolicy ? breaker : null}
                start={capital}
                dReduce={hasPolicy ? (finite(policy.d_reduce) ?? 0.05) : null}
                dHalt={hasPolicy ? (finite(policy.d_halt) ?? 0.1) : null}
                grossCap={hasPolicy ? (finite(policy.gross_cap) ?? 1) : null}
                reduceScale={hasPolicy ? (finite(policy.reduce_scale) ?? 0.5) : null}
                holdings={Object.fromEntries(
                  holdings.map(([symbol, q]) => [symbol, number(q)]),
                )}
                bars={bars}
                benchmarkSymbol={text(config.benchmark) || "SPY"}
                tradedSymbols={tradedSymbols}
              />
            </section>

            <section
              className="bot-section"
              aria-labelledby={heading + "-alloc"}
            >
              <h3 id={heading + "-alloc"}>Allocation</h3>
              <AllocationBar slices={slices} cash={cash} />
            </section>

            <dl className="bot-metrics">
              <div>
                <dt>Equity</dt>
                <dd>{usd(equity)}</dd>
              </div>
              <div>
                <dt>Cash</dt>
                <dd>{usd(cash)}</dd>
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
                <dd>
                  {breakerDrawdown === null ? "—" : percent(breakerDrawdown)}
                </dd>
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

            <section
              className="bot-section bot-orders"
              aria-labelledby={heading + "-trades"}
            >
              {queued.length > 0 && (
                <div>
                  <h3>Queued orders</h3>
                  <ul className="bot-queue">
                    {queued.map((order, index) => (
                      <li key={text(order.id) || index}>
                        Next bar open: {orderText(order)}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              <div>
                <h3 id={heading + "-trades"}>Recent trades</h3>
                {recent.length ? (
                  <ul className="bot-fills">
                    {recent.map((fill, index) => {
                      const sell = text(fill.side) === "sell";
                      return (
                        <li key={text(fill.id) || index}>
                          <span className={"bot-side " + (sell ? "sell" : "buy")}>
                            {sell ? "Sell" : "Buy"}
                          </span>
                          <strong>{text(fill.symbol)}</strong>
                          <span>
                            {quantity(number(fill.quantity))} at{" "}
                            {usd(number(fill.price))}
                          </span>
                          <time dateTime={text(fill.timestamp)}>
                            {when(fill.timestamp)}
                          </time>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <p className="bot-callout">No trades executed yet</p>
                )}
              </div>
            </section>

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
                <p className="bot-trace-empty">
                  No risk interventions recorded yet
                </p>
              )}
            </details>
          </>
        )}
        {view === "baselines" && <BaselinesView account={account} />}
        {view === "supervisor" && <SupervisorView account={account} />}
      </div>
    </article>
  );
}

const baselineNames: Record<string, string> = {
  buy_hold: "Buy & hold",
  equal_weight: "Equal weight",
  min_volatility: "Min volatility",
  hrp: "HRP",
  tsmom: "TSMOM",
  momentum_12_1: "Momentum 12-1",
  reversal_5d: "Reversal 5d",
  random_control: "Random control",
};
const baselineOrder = Object.keys(baselineNames);

function interval(value: Json | undefined): [number, number] | null {
  return Array.isArray(value) &&
    value.length === 2 &&
    typeof value[0] === "number" &&
    typeof value[1] === "number"
    ? [value[0], value[1]]
    : null;
}

function baselineRow(
  key: string,
  name: string,
  metrics: Record<string, Json>,
  target = false,
): BaselineRow {
  return {
    key,
    name,
    target,
    sharpe: finite(metrics.sharpe),
    ci: interval(metrics.sharpe_ci_95),
    totalReturn: finite(metrics.total_return),
    maxDrawdown: finite(metrics.max_drawdown),
    note: metrics.baseline_only === true ? "(baseline only)" : undefined,
  };
}

/** M2b: the newest recorded `bot_eval` report for this bot's strategy and history. */
function BaselinesView({ account }: { account: RecordData }) {
  const { reports, active, submit, busy } = useWorkspace();
  const [impactModel, setImpactModel] = useState<"fixed" | "almgren">("fixed");
  const config = record(account.config);
  const datasetId = text(config.dataset_id);
  const strategyId = text(config.strategy_id);
  const policy = account.risk_policy ?? config.risk_policy;
  const report = reports
    .filter((r) => {
      const result = record(r.result);
      return (
        text(r.name) === "bot_eval" &&
        text(result.dataset_id) === datasetId &&
        text(result.strategy_id) === strategyId
      );
    })
    .sort((a, b) => text(a.created_at).localeCompare(text(b.created_at)))
    .at(-1);
  const job = active.find((j) => {
    const args = record(j.arguments);
    return (
      j.operation === "bot_eval" &&
      args.dataset_id === datasetId &&
      args.strategy_id === strategyId
    );
  });

  function evaluate() {
    const body: Record<string, Json> = {
      dataset_id: datasetId,
      strategy_id: strategyId,
      capital: finite(config.capital) ?? 100000,
      impact_model: impactModel,
    };
    if (policy && typeof policy === "object" && !Array.isArray(policy))
      body.risk_policy = policy;
    void submit("bot/evaluate", body);
  }

  const result = record(report?.result);
  const target = record(result.target);
  const baselines = record(result.baselines);
  const keys = [
    ...baselineOrder.filter((k) => k in baselines),
    ...Object.keys(baselines).filter((k) => !baselineOrder.includes(k)),
  ];
  const chartRows: BaselineRow[] = [
    baselineRow("target", "Your strategy", target, true),
    ...keys.map((k) =>
      baselineRow(k, baselineNames[k] ?? label(k), record(baselines[k])),
    ),
  ];
  const skipped = rows(result.skipped_baselines).map((s) => record(s));
  const overfitting = record(result.overfitting);
  const dsr = record(overfitting.deflated_sharpe);
  const pbo = record(overfitting.pbo);
  const trials = finite(overfitting.trial_count_used) ?? finite(result.trial_count_used);
  const paired = record(result.paired_comparisons);
  const turnover = finite(target.annualized_turnover);
  const breakEven = finite(target.break_even_cost_bps);
  const topShare = finite(target.top_5_day_profit_share);
  const takeaways = Array.isArray(result.statistical_takeaways)
    ? result.statistical_takeaways.filter((t): t is string => typeof t === "string")
    : [];
  const costs = record(result.costs);
  const period = record(result.period);

  return (
    <div className="bot-view-stack">
      <section className="bot-section">
        <div className="bot-section-head">
          <h3>Costed baselines</h3>
          <label className="bot-select">
            <span>Impact model</span>
            <select
              value={impactModel}
              onChange={(e) =>
                setImpactModel(e.target.value === "almgren" ? "almgren" : "fixed")
              }
            >
              <option value="fixed">Fixed bps</option>
              <option value="almgren">Almgren (2005) nonlinear</option>
            </select>
          </label>
          <button
            type="button"
            className="primary"
            disabled={busy || Boolean(job) || !datasetId || !strategyId}
            onClick={evaluate}
          >
            Evaluate vs baselines
          </button>
        </div>
        {job ? (
          <p className="bot-callout" role="status">
            Running costed baseline evaluation…
            {job.progress > 0 && job.progress < 1
              ? " " + Math.round(job.progress * 100) + "%"
              : ""}
          </p>
        ) : !report ? (
          <p className="bot-callout">
            Compare this strategy, after simulated costs, with locked baseline
            strategies on the same market history.
          </p>
        ) : null}
        {report && (
          <p className="bot-note">
            Evaluated {when(report.created_at)}
            {text(period.start) && text(period.end)
              ? " · " + when(period.start).slice(0, 10) + " to " + when(period.end).slice(0, 10)
              : ""}
            {" · "}
            {costs.risk_policy_applied === true ? "Risk gate applied" : "No risk gate"}
            {typeof costs.slippage_bps === "number"
              ? " · " + costs.slippage_bps + " bps slippage"
              : ""}
            {text(costs.impact_model) === "almgren"
              ? " · Almgren (2005) impact"
              : ""}
          </p>
        )}
      </section>

      {report && (
        <>
          <section className="bot-section" aria-label="Net Sharpe comparison">
            <h3>Net Sharpe vs baselines</h3>
            <BaselineComparisonChart rows={chartRows} />
            {skipped.length > 0 && (
              <ul className="bot-skipped" aria-label="Skipped baselines">
                {skipped.map((s) => (
                  <li key={text(s.name)}>
                    <strong>
                      {baselineNames[text(s.name)] ?? label(text(s.name))}
                    </strong>{" "}
                    skipped: {text(s.reason)}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="bot-section">
            <h3>Overfitting and costs</h3>
            <dl className="bot-score">
              <div>
                <dt>Deflated Sharpe</dt>
                <dd>
                  {finite(dsr.dsr) === null
                    ? "Insufficient sample"
                    : finite(dsr.dsr)!.toFixed(2)}
                </dd>
              </div>
              <div>
                <dt>Trials counted</dt>
                <dd>{trials === null ? "—" : trials}</dd>
              </div>
              <div>
                <dt>PBO</dt>
                <dd>
                  {finite(pbo.pbo) === null
                    ? "Insufficient sample"
                    : percent(finite(pbo.pbo)!)}
                </dd>
                {finite(pbo.pbo) === null && text(pbo.reason) && (
                  <p>{text(pbo.reason)}</p>
                )}
              </div>
              <div>
                <dt>Annualized turnover</dt>
                <dd>{turnover === null ? "—" : turnover.toFixed(2) + "×"}</dd>
              </div>
              <div>
                <dt>Break-even cost</dt>
                <dd>
                  {breakEven === null ? "Not defined" : Math.round(breakEven) + " bps"}
                </dd>
                {breakEven === null && (
                  <p>
                    {turnover !== null && turnover <= 0
                      ? "No trading turnover."
                      : "No excess return over the risk-free rate."}
                  </p>
                )}
              </div>
              <div>
                <dt>Top-5-day profit share</dt>
                <dd>
                  {topShare === null ? "—" : percent(topShare)}
                  {topShare !== null && topShare >= 0.7 && (
                    <span className="bot-flag">Fragile</span>
                  )}
                </dd>
              </div>
              {(["equal_weight", "buy_hold"] as const).map((name) => {
                const p = record(paired[name]);
                const ci = interval(p.ci_95);
                const diff = finite(p.diff_sharpe);
                const ok = text(p.status) === "ok" && ci && diff !== null;
                return (
                  <div key={name}>
                    <dt>Paired vs {name}</dt>
                    <dd>
                      {ok
                        ? (diff! >= 0 ? "+" : "") + diff!.toFixed(2) + " Sharpe"
                        : paired[name]
                          ? "Not compared"
                          : "Not run"}
                    </dd>
                    <p>
                      {ok
                        ? "95%: " +
                          ci![0].toFixed(2) +
                          " to " +
                          ci![1].toFixed(2) +
                          (ci![0] > 0
                            ? " · beats it"
                            : ci![1] < 0
                              ? " · trails it"
                              : " · not distinguishable")
                        : text(p.reason) || "Baseline did not run on this history."}
                    </p>
                  </div>
                );
              })}
            </dl>
          </section>

          {takeaways.length > 0 && (
            <section className="bot-section">
              <h3>Takeaways</h3>
              <ul className="bot-takeaways">
                {takeaways.map((line, index) => (
                  <li key={index}>{line}</li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}
    </div>
  );
}

const verdictNames: Record<string, string> = {
  approve: "Approve",
  hold: "Hold",
  reduce: "Reduce",
};
const median = (values: number[]) => {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = sorted.length >> 1;
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
};
const numbers = (value: Json | undefined) =>
  Array.isArray(value)
    ? value.filter((v): v is number => typeof v === "number" && Number.isFinite(v))
    : [];

/** The current time, refreshed every 30 seconds, so cooldowns lift on their own. */
function useNow() {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 30000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

/** Metric rows of the shadow comparison: label, recorded key, formatter. */
const shadowRows: [string, string, (v: number) => string][] = [
  ["Net return", "net_return", signedPercent],
  ["Sharpe (per bar)", "sharpe_per_bar", (v) => v.toFixed(3)],
  ["Turnover", "turnover", (v) => v.toFixed(2) + "×"],
  ["Max drawdown", "max_drawdown", percent],
];
const shadowColumns: [string, string][] = [
  ["Unsupervised", "baseline"],
  ["0ms deadband", "deadband"],
  ["Qwen shadow", "qwen_shadow"],
];

/**
 * The comparison endpoint answers with the three paths side by side. It may
 * wrap them one level down, so look for the object that holds them.
 */
function shadowPaths(data: Record<string, Json>): Record<string, Json> | null {
  if (data.qwen_shadow && typeof data.qwen_shadow === "object") return data;
  for (const value of Object.values(data)) {
    const inner = record(value);
    if (inner.qwen_shadow && typeof inner.qwen_shadow === "object") return inner;
  }
  return null;
}

/** Recorded Qwen verdicts replayed against a rule that vetoes after a drop. */
function ShadowComparison({ id }: { id: string }) {
  const [result, setResult] = useState<Record<string, Json> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function compare() {
    setLoading(true);
    setError(null);
    try {
      setResult(
        record(await api<Record<string, Json>>("paper-accounts/" + id + "/shadow-eval")),
      );
    } catch (e) {
      setResult(null);
      setError(e instanceof Error ? e.message : "The comparison could not be loaded.");
    } finally {
      setLoading(false);
    }
  }

  const paths = result ? shadowPaths(result) : null;
  const bars = finite(paths?.bars) ?? 0;
  const used = finite(paths?.verdicts_used) ?? 0;
  const ignored = finite(paths?.degraded_ignored) ?? 0;
  const params = record(paths?.deadband_params);
  const verdict = !paths || bars < 2 || used < 1
    ? "Need more bars/verdicts"
    : paths.qwen_beats_deadband === true
      ? "Beats 0ms deadband"
      : "Does not beat 0ms deadband yet";

  return (
    <section className="bot-section" aria-label="Shadow comparison">
      <div className="bot-section-head">
        <h3>Shadow vs deadband</h3>
        <button type="button" disabled={loading} onClick={() => void compare()}>
          Compare vs 0ms deadband
        </button>
      </div>
      {loading && (
        <p className="bot-callout" role="status">
          Comparing recorded verdicts…
        </p>
      )}
      {error && (
        <p className="bot-hint" role="alert">
          {error}
        </p>
      )}
      {!result && !error && !loading && (
        <p className="bot-callout">
          Replays the recorded Qwen verdicts against a fixed rule that sits out
          a few bars after a sharp one-bar drop, after simulated costs.
        </p>
      )}
      {result && (
        <>
          <p>
            <span
              className={
                "bot-verdict " +
                (verdict.startsWith("Beats") ? "v-approve" : "v-hold")
              }
              role="status"
            >
              {verdict}
            </span>
          </p>
          {paths ? (
            <>
              <div
                className="bot-table"
                role="region"
                aria-label="Shadow comparison figures"
                tabIndex={0}
              >
                <table>
                  <thead>
                    <tr>
                      <th scope="col">Measure</th>
                      {shadowColumns.map(([title]) => (
                        <th scope="col" key={title}>
                          {title}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {shadowRows.map(([title, key, format]) => (
                      <tr key={key}>
                        <th scope="row">{title}</th>
                        {shadowColumns.map(([column, path]) => {
                          const value = finite(record(paths[path])[key]);
                          return (
                            <td key={column}>
                              {value === null ? "—" : format(value)}
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="bot-note">
                {bars} bars · {used} {used === 1 ? "verdict" : "verdicts"} used
                {ignored > 0 ? " · " + ignored + " offline fallbacks ignored" : ""}
                {finite(params.deadband) !== null
                  ? " · deadband " + percent(finite(params.deadband)!) +
                    " drop, " + (finite(params.cooldown_bars) ?? 0) + "-bar pause"
                  : ""}
              </p>
            </>
          ) : (
            <p className="bot-callout">
              {text(result.reason) ||
                text(result.message) ||
                "Not enough recorded bars or verdicts to compare yet."}
            </p>
          )}
        </>
      )}
    </section>
  );
}

/** M3: the Qwen supervisor's settings, budget and recorded verdicts. */
function SupervisorView({ account }: { account: RecordData }) {
  const { active, submit, busy } = useWorkspace();
  const now = useNow();
  const id = account.id;
  const policy = record(account.supervisor_policy);
  const configured = Boolean(account.supervisor_policy);
  const enabled = policy.enabled !== false;
  const enforce = text(policy.mode) === "enforce";
  const cooldown = finite(policy.cooldown_minutes) ?? 60;
  const budget = finite(policy.daily_budget) ?? 12;
  const holdOnFailure = text(policy.fallback) === "hold";
  const observed = record(account.supervisor_state);
  const today = new Date(now).toISOString().slice(0, 10);
  const count = text(observed.daily_day) === today ? number(observed.daily_count) : 0;
  const lastReview = Date.parse(text(observed.last_review_at));
  const nextAllowed = Number.isFinite(lastReview)
    ? lastReview + cooldown * 60000
    : null;
  const cooling = cooldown > 0 && nextAllowed !== null && now < nextAllowed;
  const warm = median(numbers(observed.warm_latencies_ms));
  const cold = median(numbers(observed.cold_latencies_ms));
  const verdicts = rows(account.supervisor_verdicts)
    .map((v) => record(v))
    .reverse();
  const job = active.find(
    (j) => j.operation === "bot_review" && record(j.arguments).paper_id === id,
  );
  const blocked = !enabled
    ? "The supervisor is turned off for this bot."
    : count >= budget
      ? "Today's review budget is used up."
      : cooling
        ? "Cooling down until " + when(new Date(nextAllowed!).toISOString()) + "."
        : "";
  const hint = "bot-review-hint-" + id;

  return (
    <div className="bot-view-stack">
      <section className="bot-section">
        <div className="bot-section-head">
          <h3>Qwen supervisor</h3>
          <button
            type="button"
            className="primary"
            disabled={busy || Boolean(job) || Boolean(blocked)}
            aria-describedby={blocked ? hint : undefined}
            onClick={() =>
              void submit("paper-accounts/" + id + "/review", {
                trigger: "manual",
              })
            }
          >
            Ask Qwen supervisor
          </button>
        </div>
        <p className="bot-story">
          {!enabled
            ? "Turned off — no reviews are requested."
            : enforce
              ? "Enforce mode — can hold or scale down pending buys."
              : "Shadow mode — observes and logs verdicts without touching orders."}
          {configured ? "" : " Default settings."}
        </p>
        {job && (
          <p className="bot-callout" role="status">
            Asking Qwen supervisor…
          </p>
        )}
        {blocked && !job && (
          <p className="bot-hint" id={hint}>
            {blocked}
          </p>
        )}
        <dl className="bot-score">
          <div>
            <dt>Mode</dt>
            <dd>{enforce ? "Enforce" : "Shadow"}</dd>
          </div>
          <div>
            <dt>Reviews today</dt>
            <dd>
              {count} / {budget}
            </dd>
          </div>
          <div>
            <dt>Cooldown</dt>
            <dd>{cooldown} min</dd>
          </div>
          <div>
            <dt>If unavailable</dt>
            <dd>{holdOnFailure ? "Hold" : "Approve"}</dd>
          </div>
          <div>
            <dt>Prompt prefix</dt>
            <dd>
              {warm === null && cold === null
                ? "No timings yet"
                : [
                    warm !== null ? "Warm " + Math.round(warm) + " ms" : "",
                    cold !== null ? "Cold " + Math.round(cold) + " ms" : "",
                  ]
                    .filter(Boolean)
                    .join(" · ")}
            </dd>
          </div>
        </dl>
      </section>

      <ShadowComparison id={id} />

      <section className="bot-section" aria-label="Supervisor verdicts">
        <h3>Verdicts</h3>
        {verdicts.length ? (
          <ol className="bot-verdicts">
            {verdicts.map((v, index) => {
              const verdict = text(v.verdict);
              const ms = finite(v.prompt_eval_duration_ms);
              const enforced = record(v.enforced);
              return (
                <li key={text(v.id) || index}>
                  <div className="bot-trace-top">
                    <span className={"bot-verdict v-" + verdict}>
                      {verdictNames[verdict] ?? label(verdict || "verdict")}
                    </span>
                    <time dateTime={text(v.available_at)}>
                      {when(v.available_at)}
                    </time>
                  </div>
                  {text(v.rationale) && <p>{text(v.rationale)}</p>}
                  <ul className="bot-badges" aria-label="Verdict details">
                    <li>{text(v.mode) === "enforce" ? "Enforce" : "Shadow"}</li>
                    {ms !== null && (
                      <li>
                        {v.prefix_warm === true
                          ? "Warm cache (" + Math.round(ms) + " ms)"
                          : "Cold (" + Math.round(ms) + " ms)"}
                      </li>
                    )}
                    {v.stale_verdict === true && <li className="warn">Stale</li>}
                    {v.degraded === true && (
                      <li className="warn">Offline fallback</li>
                    )}
                    {v.enforced && (
                      <li>
                        Enforced: {number(enforced.cancelled)} cancelled,{" "}
                        {number(enforced.scaled)} scaled
                      </li>
                    )}
                    {text(v.trigger) && <li>{label(text(v.trigger))}</li>}
                  </ul>
                </li>
              );
            })}
          </ol>
        ) : (
          <p className="bot-callout">No supervisor verdicts yet</p>
        )}
      </section>
    </div>
  );
}
