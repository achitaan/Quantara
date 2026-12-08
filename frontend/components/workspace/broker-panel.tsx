"use client";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api } from "@/lib/client";
import { text } from "@/lib/format";
import { useWorkspace } from "./workspace-provider";

/**
 * Interactive Brokers (Canada) through the local Client Portal Gateway.
 *
 * Collapsed by default, so `#bot` makes no broker calls until the owner opens
 * it. Every figure is what the API returned (`broker/snapshot`, which reads
 * the gateway); nothing here computes a balance or decides to trade. An order
 * is only ever proposed, then sent when the owner approves it; a live
 * (real-money) account needs a second, explicit confirmation with the owner's
 * Quantara password. Every approval is pinned to the account and environment
 * shown on the card. An order whose submission ended without a reply is
 * `unknown`: it is pinned first and can only be checked at IBKR (a sync),
 * never approved or dismissed again.
 *
 * The rebalance planner shows what `broker/rebalance-plan` computed (legs,
 * Almgren estimates, CRA superficial-loss flags) and stages the legs as
 * pending approvals; staging never contacts IBKR. "Sync executions" shows
 * the shortfall figures `broker/sync` measured from IBKR's fills.
 */

type Gateway = {
  reachable: boolean;
  authenticated: boolean;
  connected?: boolean;
  competing?: boolean;
  message?: string | null;
  error?: string | null;
};

type BrokerConfig = {
  account_id: string | null;
  environment: "paper" | "live";
  max_order_notional: number;
  max_daily_orders: number;
  max_daily_notional: number;
  allowed_symbols: string[];
  allow_short: boolean;
  kill_switch: boolean;
  kill_switch_reason?: string | null;
  kill_switch_at?: string | null;
  kill_switch_sweep_verified?: boolean | null;
};

type BrokerOrder = {
  id: string;
  symbol: string;
  side: "BUY" | "SELL";
  quantity: number;
  order_type: "LMT" | "MKT";
  limit_price?: number | null;
  estimated_price?: number | null;
  tif?: string;
  currency?: string;
  note?: string;
  status: string;
  c_oid?: string;
  estimated_notional?: number | null;
  preflight_warnings?: string[];
  /** IBKR's precautionary warnings, which an `awaiting_confirmation` order waits on. */
  warnings?: string[];
  last_error?: string | null;
  broker_order_id?: string | null;
  broker_status?: string | null;
  environment?: string;
  account_id?: string | null;
  created_at?: string;
  filled_qty?: number | null;
  avg_fill_price?: number | null;
  commission?: number | null;
  shortfall_bps?: number | null;
  shortfall_dollars?: number | null;
  predicted_impact_bps?: number | null;
};

/** One planned order, as `broker/rebalance-plan` returned it (SELL legs first). */
type PlanLeg = {
  symbol: string;
  side: "BUY" | "SELL";
  quantity: number;
  order_type: "LMT" | "MKT";
  limit_price?: number | null;
  estimated_price?: number | null;
  currency?: "CAD" | "USD";
  note?: string;
  notional?: number | null;
  current_weight?: number | null;
  target_weight?: number | null;
  predicted_impact_bps?: number | null;
  predicted_impact_dollars?: number | null;
  superficial_loss_risk?: boolean;
  tax_warning?: string | null;
  preflight_warnings?: string[];
};

type SkippedLeg = { symbol: string };

type Plan = {
  total_equity: number;
  currency: string;
  legs: PlanLeg[];
  skipped_deadband?: SkippedLeg[];
  skipped_no_price?: SkippedLeg[];
  skipped_too_small?: SkippedLeg[];
  fx_note?: string | null;
  note?: string | null;
  dry_run?: boolean;
  dry_run_warning?: string | null;
  paper_account_id?: string | null;
  summary: {
    leg_count: number;
    buy_count: number;
    sell_count: number;
    total_turnover_dollars: number;
    total_predicted_impact_dollars: number;
    superficial_loss_warnings: number;
    blocked_legs?: number;
  };
};

type ExecutionSummary = {
  fills_count: number;
  avg_shortfall_bps?: number | null;
  total_shortfall_dollars?: number | null;
  total_commission?: number | null;
  avg_predicted_impact_bps?: number | null;
  slippage_drift_alert?: boolean;
};

type SyncResult = {
  synced_at?: string;
  updated_count: number;
  orders: BrokerOrder[];
  execution_summary: ExecutionSummary;
};

type Balance = {
  currency?: string;
  cashbalance?: number | null;
  netliquidationvalue?: number | null;
  stockmarketvalue?: number | null;
};

type Position = {
  conid?: number | string | null;
  symbol?: string | null;
  position?: number | null;
  mkt_value?: number | null;
  currency?: string | null;
};

type Snapshot = {
  gateway: Gateway;
  config: BrokerConfig;
  live_env_enabled: boolean;
  accounts?: { id?: string | null }[];
  balances: Record<string, Balance>;
  positions: Position[];
  orders: BrokerOrder[];
  errors?: string[];
};

type KillResult = {
  kill_switch: boolean;
  cancelled_broker_orders?: unknown[];
  cancel_errors?: string[];
  sweep_verified?: boolean;
  config: BrokerConfig;
};

type Message = { kind: "ok" | "error"; text: string };

const SYMBOL = /^[A-Z][A-Z0-9.\-]{0,14}$/;
const ACCOUNT = /^[A-Z0-9]{2,32}$/;

const money = (value: number | null | undefined, currency?: string | null) =>
  typeof value === "number" && Number.isFinite(value)
    ? new Intl.NumberFormat("en-CA", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      }).format(value) + (currency ? " " + currency : "")
    : "—";
const qty = (value: number | null | undefined) =>
  typeof value === "number" && Number.isFinite(value)
    ? new Intl.NumberFormat("en-CA", { maximumFractionDigits: 4 }).format(value)
    : "—";

/** The API's message in plain words; validation lists become "field: problem". */
function plain(error: unknown, fallback: string) {
  const raw = error instanceof Error ? error.message : "";
  if (!raw) return fallback;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      const parts = parsed
        .map((item) => {
          const entry = item as { loc?: unknown[]; msg?: string };
          const field = Array.isArray(entry.loc)
            ? String(entry.loc[entry.loc.length - 1] ?? "")
            : "";
          return entry.msg
            ? (field && field !== "body" ? field.replace(/_/g, " ") + ": " : "") +
                entry.msg
            : "";
        })
        .filter(Boolean);
      if (parts.length) return parts.join(". ");
    }
  } catch {
    // Not JSON: the server already sent plain words.
  }
  return raw;
}

const statusNames: Record<string, string> = {
  pending_approval: "Pending approval",
  awaiting_confirmation: "Awaiting IBKR confirmation",
  submitting: "Submitting",
  unknown: "Unknown — check at IBKR",
  submitted: "Submitted",
  partially_filled: "Partially filled",
  cancelling: "Cancelling",
  filled: "Filled",
  cancelled: "Cancelled",
  rejected: "Rejected",
  dismissed: "Dismissed",
};

/**
 * Orders that need the owner, in the order they are pinned: an `unknown` order
 * (IBKR may already hold it) first, then one waiting on IBKR's warnings, then proposals.
 */
const attentionRank: Record<string, number> = {
  unknown: 0,
  awaiting_confirmation: 1,
  pending_approval: 2,
};

/** Working orders that can be cancelled at IBKR. */
const cancellable = (status: string) =>
  status === "submitted" || status === "partially_filled";

/** "Account DU7654321 · Paper": what an approval is pinned to. */
const pinWords = (order: BrokerOrder, account: string | null, environment: string) =>
  "Account " +
  (order.account_id || account || "not set") +
  " · " +
  ((order.environment || environment) === "live" ? "Live" : "Paper");

const SWEEP_UNVERIFIED =
  "Broker kill switch is on, but open IBKR orders could not be verified — check IBKR directly.";
const CRA_SCOPE = "Checks prior 30-day buys only; CRA rules also cover 30 days after a sale.";

const finite = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value);

/** "+12.4 bps": a signed shortfall (positive is a cost), or "—". */
const signedBps = (value: number | null | undefined) =>
  finite(value) ? (value > 0 ? "+" : "") + value.toFixed(1) + " bps" : "—";

/** "0.18 bps": a pre-trade estimate, or "—". */
const bps = (value: number | null | undefined) =>
  finite(value) ? value.toFixed(2) + " bps" : "—";

const percent = (value: number | null | undefined) =>
  finite(value) ? (value * 100).toFixed(2) + "%" : "—";

/** "$52.50" or "−$3.00". */
const dollars = (value: number | null | undefined) =>
  finite(value) ? (value < 0 ? "−$" : "$") + money(Math.abs(value)) : "—";

const plural = (count: number, one: string, many: string) =>
  count + " " + (count === 1 ? one : many);

/**
 * "XIU.TO=0.6, SPY=0.4" as {symbol: number}. Returns the problem in words
 * instead when an entry cannot be read.
 */
function parsePairs(raw: string, what: string): Record<string, number> | string {
  const out: Record<string, number> = {};
  for (const part of raw.split(/[,;\n]+/)) {
    const entry = part.trim();
    if (!entry) continue;
    const match = entry.match(/^([^=:\s]+)\s*[=:]\s*(\S+)$/);
    const symbol = match ? match[1].toUpperCase() : "";
    const value = match ? Number(match[2]) : NaN;
    if (!match || !SYMBOL.test(symbol))
      return "Could not read “" + entry + "”. Write " + what + " as SYMBOL=NUMBER, such as XIU.TO=0.6.";
    if (!Number.isFinite(value) || value < 0)
      return "The " + what + " for " + symbol + " must be a number of zero or more.";
    out[symbol] = value;
  }
  return out;
}

/** "BUY 10 XIU.TO", the order in words. */
const orderWords = (order: BrokerOrder) =>
  order.side + " " + qty(order.quantity) + " " + order.symbol;

/** "LMT 35.00 CAD · DAY" or "MKT ≈ 35.00 CAD (estimate) · DAY". */
function priceWords(order: BrokerOrder) {
  const price =
    order.order_type === "LMT"
      ? "Limit " + money(order.limit_price, order.currency)
      : "Market, est. " + money(order.estimated_price, order.currency);
  return price + (order.tif ? " · " + order.tif : "");
}

/** "Filled 10 of 10 at 35.12 CAD · Shortfall +35.0 bps (52.50 CAD) · Commission 1.50 CAD". */
function fillWords(order: BrokerOrder) {
  const parts = [
    "Filled " +
      qty(order.filled_qty ?? 0) +
      " of " +
      qty(order.quantity) +
      (finite(order.avg_fill_price)
        ? " at avg " + money(order.avg_fill_price, order.currency)
        : ""),
  ];
  if (finite(order.shortfall_bps))
    parts.push(
      "Shortfall " +
        signedBps(order.shortfall_bps) +
        (finite(order.shortfall_dollars)
          ? " (" + money(order.shortfall_dollars, order.currency) + ")"
          : ""),
    );
  if (finite(order.predicted_impact_bps))
    parts.push("Predicted " + bps(order.predicted_impact_bps));
  if (finite(order.commission) && order.commission > 0)
    parts.push("Commission " + money(order.commission, order.currency));
  return parts.join(" · ");
}

export function BrokerPanel() {
  const [open, setOpen] = useState(false);
  return (
    <section className="bot-block bot-broker" aria-label="IBKR Canada broker">
      <details
        className="bot-disclosure"
        onToggle={(event) => setOpen((event.currentTarget as HTMLDetailsElement).open)}
      >
        <summary>Broker (IBKR Canada)</summary>
        {open && <BrokerBody />}
      </details>
    </section>
  );
}

function BrokerBody() {
  const [snap, setSnap] = useState<Snapshot | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [killBusy, setKillBusy] = useState(false);
  const [notice, setNotice] = useState<Message | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [execution, setExecution] = useState<ExecutionSummary | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      setSnap(await api<Snapshot>("broker/snapshot"));
    } catch (e) {
      setLoadError(plain(e, "The broker status could not be loaded."));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const replaceOrder = useCallback((order: BrokerOrder) => {
    setSnap((current) => {
      if (!current) return current;
      const known = current.orders.some((o) => o.id === order.id);
      return {
        ...current,
        orders: known
          ? current.orders.map((o) => (o.id === order.id ? order : o))
          : [order, ...current.orders],
      };
    });
  }, []);

  /** After a refused action, the server's own record of every order. */
  const reloadOrders = useCallback(async () => {
    try {
      const orders = await api<BrokerOrder[]>("broker/orders");
      if (Array.isArray(orders))
        setSnap((current) => (current ? { ...current, orders } : current));
    } catch {
      // The refusal message is already shown; the list stays as it was.
    }
  }, []);

  if (!snap)
    return (
      <div className="broker-body">
        {loading && (
          <p className="bot-callout" role="status">
            Checking the IBKR gateway…
          </p>
        )}
        {loadError && (
          <>
            <p className="broker-alert" role="alert">
              {loadError}
            </p>
            <div className="bot-actions">
              <button type="button" disabled={loading} onClick={() => void load()}>
                Refresh
              </button>
            </div>
          </>
        )}
      </div>
    );

  const { gateway, config } = snap;
  const connected = gateway.reachable && gateway.authenticated;
  const killSwitch = Boolean(config.kill_switch);
  const live = config.environment === "live";
  const balances = Object.entries(snap.balances ?? {});
  const positions = snap.positions ?? [];

  async function toggleKill() {
    setKillBusy(true);
    setNotice(null);
    try {
      const result = await api<KillResult>("broker/kill-switch", {
        active: !killSwitch,
        reason: killSwitch
          ? "Operator released broker kill switch"
          : "Operator broker kill switch",
      });
      setSnap((current) =>
        current
          ? {
              ...current,
              config: {
                ...result.config,
                kill_switch_sweep_verified:
                  typeof result.sweep_verified === "boolean"
                    ? result.sweep_verified
                    : result.config.kill_switch_sweep_verified,
              },
            }
          : current,
      );
      const cancelled = result.cancelled_broker_orders?.length ?? 0;
      const problems = result.cancel_errors ?? [];
      setNotice({
        kind: "ok",
        text: result.kill_switch
          ? "Broker kill switch engaged. Cancellation requested at IBKR for " +
            plural(cancelled, "open buy order", "open buy orders") +
            "." +
            (problems.length ? " " + problems.join(" ") : "")
          : "Broker kill switch released. New buys may be approved within the safety caps.",
      });
      // Engaging moves swept orders to "cancelling"; show the server's own list.
      if (result.kill_switch) void reloadOrders();
    } catch (e) {
      setNotice({ kind: "error", text: plain(e, "The kill switch could not be changed.") });
    } finally {
      setKillBusy(false);
    }
  }

  async function syncExecutions() {
    setSyncing(true);
    setNotice(null);
    try {
      const result = await api<SyncResult>("broker/sync", {});
      if (Array.isArray(result.orders))
        setSnap((current) => (current ? { ...current, orders: result.orders } : current));
      setExecution(result.execution_summary ?? null);
      const updated = result.updated_count ?? 0;
      setNotice({
        kind: "ok",
        text:
          updated === 0
            ? "Executions synced. No order changed at IBKR."
            : "Executions synced. " +
              plural(updated, "order was", "orders were") +
              " updated from IBKR.",
      });
    } catch (e) {
      setNotice({ kind: "error", text: plain(e, "Executions could not be synced with IBKR.") });
    } finally {
      setSyncing(false);
    }
  }

  /** Staged plan legs join the order list, then the server's own list replaces it. */
  function staged(orders: BrokerOrder[]) {
    setSnap((current) =>
      current
        ? {
            ...current,
            orders: [
              ...orders,
              ...current.orders.filter((o) => !orders.some((n) => n.id === o.id)),
            ],
          }
        : current,
    );
    void reloadOrders();
  }

  return (
    <div className="broker-body">
      <div className="broker-status">
        <ul className="bot-pills" aria-label="Broker state">
          <li
            className={
              "bot-pill " +
              (connected ? "status-running" : gateway.reachable ? "stale" : "breaker-none")
            }
          >
            {connected
              ? "Gateway connected"
              : gateway.reachable
                ? "Gateway not signed in"
                : "Gateway offline"}
          </li>
          <li className="bot-pill">{live ? "Live (U)" : "Paper (DU)"}</li>
          {!snap.live_env_enabled && <li className="bot-pill breaker-none">Live locked</li>}
          {killSwitch && <li className="bot-pill breaker-halt">Broker kill switch on</li>}
        </ul>
        <div className="bot-actions">
          <button type="button" disabled={loading} onClick={() => void load()}>
            {loading ? "Refreshing…" : "Refresh"}
          </button>
          <button type="button" disabled={syncing} onClick={() => void syncExecutions()}>
            {syncing ? "Syncing…" : "Sync executions"}
          </button>
          <button type="button" disabled={killBusy} onClick={() => void toggleKill()}>
            {killSwitch ? "Release kill switch" : "Broker kill switch"}
          </button>
        </div>
      </div>
      {!gateway.reachable && (
        <p className="bot-hint">
          Start IBKR Client Portal Gateway at https://127.0.0.1:5000 to connect.
        </p>
      )}
      {gateway.reachable && !gateway.authenticated && (
        <p className="bot-hint">
          Sign in to the gateway at https://127.0.0.1:5000 in your browser, then refresh.
        </p>
      )}
      {live && !snap.live_env_enabled && (
        <p className="bot-hint">
          Live trading is locked: set IBKR_LIVE_ENABLED=true in .env and restart the API.
        </p>
      )}
      {killSwitch && (
        <p className="bot-story halted">
          New buys are blocked; sells remain allowed.
          {config.kill_switch_reason
            ? " Reason: " + config.kill_switch_reason.replace(/\.$/, "") + "."
            : ""}
        </p>
      )}
      {killSwitch && config.kill_switch_sweep_verified === false && (
        <p className="broker-alert" role="alert">
          {SWEEP_UNVERIFIED}
        </p>
      )}
      {notice && (
        <p
          className={notice.kind === "error" ? "broker-alert" : "broker-ok"}
          role={notice.kind === "error" ? "alert" : "status"}
        >
          {notice.text}
        </p>
      )}
      {loadError && (
        <p className="broker-alert" role="alert">
          {loadError}
        </p>
      )}
      {snap.errors && snap.errors.length > 0 && (
        <ul className="broker-notes" aria-label="Gateway problems">
          {snap.errors.map((line, index) => (
            <li key={index}>{line}</li>
          ))}
        </ul>
      )}

      {execution && <ExecutionQuality summary={execution} />}

      <CapsForm config={config} onSaved={(saved) =>
        setSnap((current) => (current ? { ...current, config: saved } : current))
      } />

      {(balances.length > 0 || positions.length > 0) && (
        <section className="bot-section" aria-labelledby="broker-account-title">
          <h3 id="broker-account-title">Account balances and positions</h3>
          {balances.length > 0 && (
            <div className="bot-table" role="region" aria-label="Balances" tabIndex={0}>
              <table>
                <thead>
                  <tr>
                    <th scope="col">Currency</th>
                    <th scope="col">Cash</th>
                    <th scope="col">Net liquidation</th>
                    <th scope="col">Stock value</th>
                  </tr>
                </thead>
                <tbody>
                  {balances.map(([key, row]) => {
                    const currency = row.currency || key;
                    return (
                      <tr key={key}>
                        <th scope="row">{key === "BASE" ? "Base (" + currency + ")" : key}</th>
                        <td>{money(row.cashbalance)}</td>
                        <td>{money(row.netliquidationvalue)}</td>
                        <td>{money(row.stockmarketvalue)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
          {positions.length > 0 && (
            <div className="bot-table" role="region" aria-label="IBKR positions" tabIndex={0}>
              <table>
                <thead>
                  <tr>
                    <th scope="col">Symbol</th>
                    <th scope="col">Qty</th>
                    <th scope="col">Market value</th>
                    <th scope="col">Currency</th>
                  </tr>
                </thead>
                <tbody>
                  {positions.map((p, index) => (
                    <tr key={String(p.conid ?? index)}>
                      <th scope="row">{p.symbol || "—"}</th>
                      <td>{qty(p.position)}</td>
                      <td>{money(p.mkt_value)}</td>
                      <td>{p.currency || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      <RebalancePlanner onStaged={staged} />

      <ProposeForm onProposed={replaceOrder} />

      <Orders
        orders={snap.orders ?? []}
        live={live}
        account={config.account_id}
        environment={config.environment}
        syncing={syncing}
        onSync={syncExecutions}
        onChanged={replaceOrder}
        onRefused={reloadOrders}
      />
    </div>
  );
}

function ExecutionQuality({ summary }: { summary: ExecutionSummary }) {
  return (
    <section className="bot-section" aria-labelledby="broker-execution-title">
      <h3 id="broker-execution-title">Execution quality</h3>
      <dl className="bot-metrics broker-metrics">
        <div>
          <dt>Fills</dt>
          <dd>{summary.fills_count ?? 0}</dd>
        </div>
        <div>
          <dt>Avg shortfall</dt>
          <dd>{signedBps(summary.avg_shortfall_bps)}</dd>
        </div>
        <div>
          <dt>Total shortfall</dt>
          <dd>{summary.fills_count ? dollars(summary.total_shortfall_dollars) : "—"}</dd>
        </div>
        <div>
          <dt>Total commission</dt>
          <dd>{summary.fills_count ? dollars(summary.total_commission) : "—"}</dd>
        </div>
        <div>
          <dt>Avg predicted impact</dt>
          <dd>{bps(summary.avg_predicted_impact_bps)}</dd>
        </div>
      </dl>
      {summary.slippage_drift_alert && (
        <div className="broker-drift" role="alert">
          <span className="bot-pill breaker-halt">Slippage drift alert</span>
          <span>Live execution shortfall exceeded 2× the Almgren prediction.</span>
        </div>
      )}
      <p className="bot-note">
        Shortfall is each fill against its decision price; positive is a cost. Measured
        from IBKR executions, not computed here.
      </p>
    </section>
  );
}

function RebalancePlanner({ onStaged }: { onStaged: (orders: BrokerOrder[]) => void }) {
  const { papers } = useWorkspace();
  const [source, setSource] = useState<string>(() =>
    papers.length ? "paper:" + papers[0].id : "custom",
  );
  const [plan, setPlan] = useState<Plan | null>(null);
  const [building, setBuilding] = useState(false);
  const [staging, setStaging] = useState(false);
  const [message, setMessage] = useState<Message | null>(null);
  const custom = source === "custom" || !papers.some((p) => "paper:" + p.id === source);

  async function build(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const value = (key: string) => String(data.get(key) ?? "").trim();
    const body: Record<string, unknown> = {
      deadband_bps: Number(value("deadband_bps") || "100"),
      order_type: value("order_type") === "MKT" ? "MKT" : "LMT",
    };
    if (custom) {
      const weights = parsePairs(value("target_weights"), "target weights");
      if (typeof weights === "string") {
        setMessage({ kind: "error", text: weights });
        return;
      }
      if (!Object.keys(weights).length) {
        setMessage({
          kind: "error",
          text: "Enter target weights such as XIU.TO=0.6, XEQT.TO=0.4.",
        });
        return;
      }
      body.target_weights = weights;
    } else {
      body.paper_account_id = source.slice("paper:".length);
    }
    const prices = parsePairs(value("prices"), "prices");
    if (typeof prices === "string") {
      setMessage({ kind: "error", text: prices });
      return;
    }
    if (Object.values(prices).some((p) => p <= 0)) {
      setMessage({ kind: "error", text: "Every price must be greater than zero." });
      return;
    }
    body.prices = prices;
    const equity = value("cash_override");
    if (equity) body.cash_override = Number(equity);
    setBuilding(true);
    setMessage(null);
    setPlan(null);
    try {
      setPlan(await api<Plan>("broker/rebalance-plan", body));
    } catch (e) {
      setMessage({ kind: "error", text: plain(e, "The rebalance plan could not be built.") });
    } finally {
      setBuilding(false);
    }
  }

  async function stage() {
    if (!plan || !plan.legs.length || plan.dry_run) return;
    setStaging(true);
    setMessage(null);
    try {
      // Only the fields an order needs; the display figures stay behind.
      const legs = plan.legs.map((leg) => ({
        symbol: leg.symbol,
        side: leg.side,
        quantity: leg.quantity,
        order_type: leg.order_type,
        limit_price: leg.limit_price ?? null,
        estimated_price: leg.estimated_price ?? null,
        currency: leg.currency === "USD" ? "USD" : "CAD",
        note: (leg.note ?? "").slice(0, 240),
        predicted_impact_bps: finite(leg.predicted_impact_bps)
          ? Math.min(1000, Math.max(0, leg.predicted_impact_bps))
          : null,
      }));
      const result = await api<{ staged_count: number; orders: BrokerOrder[] }>(
        "broker/rebalance-plan/stage",
        { legs, source_paper_id: plan.paper_account_id ?? null, dry_run: false },
      );
      onStaged(result.orders ?? []);
      setPlan(null);
      setMessage({
        kind: "ok",
        text:
          "Staged " +
          plural(result.staged_count, "order", "orders") +
          " for approval. Nothing has been sent to IBKR.",
      });
    } catch (e) {
      setMessage({ kind: "error", text: plain(e, "The plan could not be staged.") });
    } finally {
      setStaging(false);
    }
  }

  const summary = plan?.summary;
  const skipped = plan
    ? [
        ["Inside the deadband", plan.skipped_deadband],
        ["No price", plan.skipped_no_price],
        ["Below one share", plan.skipped_too_small],
      ].filter((row): row is [string, SkippedLeg[]] => Array.isArray(row[1]) && row[1].length > 0)
    : [];

  return (
    <section className="bot-section" aria-labelledby="broker-plan-title">
      <h3 id="broker-plan-title">Rebalance plan</h3>
      <form className="broker-form" onSubmit={(e) => void build(e)}>
        <div className="form-grid">
          <label className="field">
            <span>Target source</span>
            <select
              name="source"
              value={custom ? "custom" : source}
              onChange={(e) => setSource(e.target.value)}
            >
              {papers.map((p) => (
                <option key={p.id} value={"paper:" + p.id}>
                  {(text(p.name) || "Paper bot") + (text(p.status) ? " (" + text(p.status) + ")" : "")}
                </option>
              ))}
              <option value="custom">Custom weights</option>
            </select>
          </label>
          {custom && (
            <label className="field">
              <span>Target weights</span>
              <input
                name="target_weights"
                required
                placeholder="XIU.TO=0.6, XEQT.TO=0.4"
                autoComplete="off"
                spellCheck={false}
                aria-describedby="broker-plan-hint"
              />
            </label>
          )}
          <label className="field">
            <span>Prices</span>
            <input
              name="prices"
              placeholder="XIU.TO=35, XEQT.TO=30"
              autoComplete="off"
              spellCheck={false}
              aria-describedby="broker-plan-hint"
            />
          </label>
          <label className="field">
            <span>Deadband (bps)</span>
            <input
              name="deadband_bps"
              type="number"
              min={0}
              max={2500}
              step="any"
              defaultValue={100}
              required
            />
          </label>
          <label className="field">
            <span>Plan order type</span>
            <select name="order_type" defaultValue="LMT">
              <option value="LMT">LMT (limit)</option>
              <option value="MKT">MKT (market)</option>
            </select>
          </label>
          <label className="field">
            <span>Dry-run equity</span>
            <input
              name="cash_override"
              type="number"
              min={0.01}
              step="any"
              placeholder="Optional when offline"
            />
          </label>
        </div>
        <p className="bot-note" id="broker-plan-hint">
          {custom
            ? "Weights are fractions of equity, comma-separated, summing to at most 1. "
            : "Targets come from the paper bot's latest weights. "}
          Prices are optional overrides; with the gateway offline, enter a dry-run equity
          and prices. Building a plan never places an order.
        </p>
        <button className="primary" disabled={building}>
          {building ? "Building…" : "Build rebalance plan"}
        </button>
      </form>
      {message && (
        <p
          className={message.kind === "error" ? "broker-alert" : "broker-ok"}
          role={message.kind === "error" ? "alert" : "status"}
        >
          {message.text}
        </p>
      )}
      {plan && summary && (
        <div className="broker-plan" aria-label="Planned orders" role="group">
          {plan.dry_run && (
            <p className="broker-notice" role="note">
              {plan.dry_run_warning || "Offline dry-run: live IBKR holdings were not read."}
            </p>
          )}
          {summary.superficial_loss_warnings > 0 && (
            <p className="broker-alert" role="alert">
              CRA 30-day superficial-loss warning on{" "}
              {plural(summary.superficial_loss_warnings, "sell leg", "sell legs")}. {CRA_SCOPE}
            </p>
          )}
          <dl className="bot-metrics broker-metrics">
            <div>
              <dt>Total equity</dt>
              <dd>{money(plan.total_equity, plan.currency)}</dd>
            </div>
            <div>
              <dt>Planned legs</dt>
              <dd>
                {plural(summary.sell_count, "sell", "sells")},{" "}
                {plural(summary.buy_count, "buy", "buys")}
              </dd>
            </div>
            <div>
              <dt>Estimated turnover</dt>
              <dd>{money(summary.total_turnover_dollars, plan.currency)}</dd>
            </div>
            <div>
              <dt>Predicted Almgren impact ($)</dt>
              <dd>{money(summary.total_predicted_impact_dollars, plan.currency)}</dd>
            </div>
          </dl>
          {plan.legs.length ? (
            <ul className="broker-orders" aria-label="Planned legs">
              {plan.legs.map((leg, index) => {
                const warnings = leg.preflight_warnings ?? [];
                return (
                  <li key={leg.side + leg.symbol + index} className="broker-order">
                    <div className="broker-order-head">
                      <span className={"bot-side " + (leg.side === "SELL" ? "sell" : "buy")}>
                        {leg.side}
                      </span>
                      <strong>
                        {qty(leg.quantity)} {leg.symbol}
                      </strong>
                      {leg.superficial_loss_risk && (
                        <span className="bot-pill breaker-halt">Superficial loss</span>
                      )}
                    </div>
                    <p className="broker-order-line">
                      {leg.order_type === "LMT"
                        ? "Limit " + money(leg.limit_price, leg.currency)
                        : "Market, est. " + money(leg.estimated_price, leg.currency)}
                      {" · Notional " + money(leg.notional, leg.currency)}
                    </p>
                    <p className="broker-order-line">
                      {"Almgren impact " +
                        bps(leg.predicted_impact_bps) +
                        " · " +
                        money(leg.predicted_impact_dollars, leg.currency)}
                      {finite(leg.target_weight)
                        ? " · Weight " +
                          percent(leg.current_weight) +
                          " to " +
                          percent(leg.target_weight)
                        : ""}
                    </p>
                    {leg.superficial_loss_risk && leg.tax_warning && (
                      <p className="broker-alert">{leg.tax_warning}</p>
                    )}
                    {warnings.length > 0 && (
                      <ul className="broker-warnings" aria-label="Safety checks">
                        {warnings.map((line, i) => (
                          <li key={i}>{line}</li>
                        ))}
                      </ul>
                    )}
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="bot-callout">
              Every holding is already within the deadband; no orders are needed.
            </p>
          )}
          {skipped.map(([label, rows]) => (
            <p className="bot-note" key={label}>
              {label}: {rows.map((r) => r.symbol).join(", ")}
            </p>
          ))}
          {plan.fx_note && <p className="bot-note">{plan.fx_note}</p>}
          {plan.note && <p className="bot-note">{plan.note}</p>}
          {plan.dry_run && (
            <p className="bot-note" id="broker-plan-dry-run">
              Dry-run plans cannot be staged; connect IBKR Gateway to stage orders.
            </p>
          )}
          <div className="bot-actions">
            <button
              type="button"
              className="primary"
              disabled={staging || plan.legs.length === 0 || Boolean(plan.dry_run)}
              aria-describedby={plan.dry_run ? "broker-plan-dry-run" : undefined}
              onClick={() => void stage()}
            >
              {staging ? "Staging…" : "Stage plan for approval"}
            </button>
          </div>
        </div>
      )}
    </section>
  );
}

function CapsForm({
  config,
  onSaved,
}: {
  config: BrokerConfig;
  onSaved: (config: BrokerConfig) => void;
}) {
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<Message | null>(null);
  // A saved config re-seeds the fields; the kill switch alone does not.
  const seed = JSON.stringify([
    config.account_id,
    config.environment,
    config.max_order_notional,
    config.max_daily_orders,
    config.max_daily_notional,
    config.allowed_symbols,
    config.allow_short,
  ]);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const value = (key: string) => String(data.get(key) ?? "").trim();
    const account = value("account_id").toUpperCase();
    const symbols = [
      ...new Set(
        value("allowed_symbols")
          .split(/[\s,]+/)
          .map((s) => s.trim().toUpperCase())
          .filter(Boolean),
      ),
    ];
    if (account && !ACCOUNT.test(account)) {
      setMessage({
        kind: "error",
        text: "Account ID must be letters and digits only, such as DU1234567.",
      });
      return;
    }
    const bad = symbols.filter((s) => !SYMBOL.test(s));
    if (bad.length) {
      setMessage({
        kind: "error",
        text: "Not a valid symbol: " + bad.join(", ") + ". Use tickers such as XIU.TO or SPY.",
      });
      return;
    }
    setSaving(true);
    setMessage(null);
    try {
      const saved = await api<BrokerConfig>(
        "broker/config",
        {
          account_id: account || null,
          environment: value("environment") === "live" ? "live" : "paper",
          max_order_notional: Number(value("max_order_notional")),
          max_daily_orders: Number(value("max_daily_orders")),
          max_daily_notional: Number(value("max_daily_notional")),
          allowed_symbols: symbols,
          allow_short: data.get("allow_short") !== null,
        },
        "PUT",
      );
      onSaved(saved);
      setMessage({ kind: "ok", text: "Safety caps saved." });
    } catch (e) {
      setMessage({ kind: "error", text: plain(e, "The safety caps could not be saved.") });
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="bot-section" aria-labelledby="broker-caps-title">
      <h3 id="broker-caps-title">Safety caps and account</h3>
      <form className="broker-form" key={seed} onSubmit={(e) => void save(e)}>
        <div className="form-grid">
          <label className="field">
            <span>Account ID</span>
            <input
              name="account_id"
              defaultValue={config.account_id ?? ""}
              placeholder="DU1234567"
              maxLength={32}
              autoComplete="off"
              spellCheck={false}
            />
          </label>
          <label className="field">
            <span>Environment</span>
            <select name="environment" defaultValue={config.environment}>
              <option value="paper">Paper (DU account)</option>
              <option value="live">Live (U account)</option>
            </select>
          </label>
          <label className="field">
            <span>Max order notional</span>
            <input
              name="max_order_notional"
              type="number"
              min={0.01}
              max={1000000}
              step="any"
              required
              defaultValue={config.max_order_notional}
            />
          </label>
          <label className="field">
            <span>Max daily orders</span>
            <input
              name="max_daily_orders"
              type="number"
              min={1}
              max={500}
              step={1}
              required
              defaultValue={config.max_daily_orders}
            />
          </label>
          <label className="field">
            <span>Max daily buy notional</span>
            <input
              name="max_daily_notional"
              type="number"
              min={0.01}
              max={5000000}
              step="any"
              required
              defaultValue={config.max_daily_notional}
            />
          </label>
          <label className="field">
            <span>Allowed symbols</span>
            <input
              name="allowed_symbols"
              defaultValue={(config.allowed_symbols ?? []).join(", ")}
              placeholder="XIU.TO, SPY"
              autoComplete="off"
              spellCheck={false}
              aria-describedby="broker-symbols-hint"
            />
          </label>
        </div>
        <p className="bot-note" id="broker-symbols-hint">
          Comma-separated. Leave empty to allow any symbol.
        </p>
        <label className="bot-check">
          <input type="checkbox" name="allow_short" defaultChecked={config.allow_short} />
          <span>Allow short selling</span>
        </label>
        <button className="primary" disabled={saving}>
          {saving ? "Saving…" : "Save safety caps"}
        </button>
      </form>
      {message && (
        <p
          className={message.kind === "error" ? "broker-alert" : "broker-ok"}
          role={message.kind === "error" ? "alert" : "status"}
        >
          {message.text}
        </p>
      )}
    </section>
  );
}

function ProposeForm({ onProposed }: { onProposed: (order: BrokerOrder) => void }) {
  const [orderType, setOrderType] = useState<"LMT" | "MKT">("LMT");
  const [sending, setSending] = useState(false);
  const [message, setMessage] = useState<Message | null>(null);

  async function propose(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const value = (key: string) => String(data.get(key) ?? "").trim();
    const symbol = value("symbol").toUpperCase();
    if (!SYMBOL.test(symbol)) {
      setMessage({
        kind: "error",
        text: "Enter a ticker such as XIU.TO (Toronto) or SPY (US).",
      });
      return;
    }
    const price = Number(value("price"));
    const body: Record<string, unknown> = {
      symbol,
      side: value("side") === "SELL" ? "SELL" : "BUY",
      quantity: Number(value("quantity")),
      order_type: orderType,
      currency: value("currency") === "USD" ? "USD" : "CAD",
      tif: value("tif") === "GTC" ? "GTC" : "DAY",
      note: value("note"),
    };
    body[orderType === "LMT" ? "limit_price" : "estimated_price"] = price;
    setSending(true);
    setMessage(null);
    try {
      const order = await api<BrokerOrder>("broker/orders/propose", body);
      onProposed(order);
      const warnings = order.preflight_warnings?.length ?? 0;
      setMessage({
        kind: "ok",
        text:
          "Proposed " +
          orderWords(order) +
          ". It waits for your approval below." +
          (warnings
            ? " " +
              warnings +
              (warnings === 1 ? " safety check would" : " safety checks would") +
              " block it right now."
            : ""),
      });
      form.reset();
      setOrderType("LMT");
    } catch (e) {
      setMessage({ kind: "error", text: plain(e, "The order could not be proposed.") });
    } finally {
      setSending(false);
    }
  }

  return (
    <section className="bot-section" aria-labelledby="broker-propose-title">
      <h3 id="broker-propose-title">Propose order</h3>
      <form className="broker-form" onSubmit={(e) => void propose(e)}>
        <div className="form-grid">
          <label className="field">
            <span>Symbol</span>
            <input
              name="symbol"
              required
              maxLength={15}
              placeholder="XIU.TO or SPY"
              autoComplete="off"
              autoCapitalize="characters"
              spellCheck={false}
            />
          </label>
          <label className="field">
            <span>Side</span>
            <select name="side" defaultValue="BUY">
              <option value="BUY">BUY</option>
              <option value="SELL">SELL</option>
            </select>
          </label>
          <label className="field">
            <span>Quantity</span>
            <input name="quantity" type="number" min={0.0001} step="any" required />
          </label>
          <label className="field">
            <span>Order type</span>
            <select
              name="order_type"
              value={orderType}
              onChange={(e) => setOrderType(e.target.value === "MKT" ? "MKT" : "LMT")}
            >
              <option value="LMT">LMT (limit)</option>
              <option value="MKT">MKT (market)</option>
            </select>
          </label>
          <label className="field">
            <span>{orderType === "LMT" ? "Limit price" : "Estimated price"}</span>
            <input name="price" type="number" min={0.0001} step="any" required />
          </label>
          <label className="field">
            <span>Currency</span>
            <select name="currency" defaultValue="CAD">
              <option value="CAD">CAD</option>
              <option value="USD">USD</option>
            </select>
          </label>
          <label className="field">
            <span>Time in force</span>
            <select name="tif" defaultValue="DAY">
              <option value="DAY">DAY</option>
              <option value="GTC">GTC</option>
            </select>
          </label>
          <label className="field">
            <span>Note</span>
            <input name="note" maxLength={240} placeholder="Optional" />
          </label>
        </div>
        <p className="bot-note">
          Proposals are saved for approval and never sent automatically.
          {orderType === "MKT" && " A market order uses the estimated price for the caps."}
        </p>
        <button className="primary" disabled={sending}>
          {sending ? "Proposing…" : "Propose order"}
        </button>
      </form>
      {message && (
        <p
          className={message.kind === "error" ? "broker-alert" : "broker-ok"}
          role={message.kind === "error" ? "alert" : "status"}
        >
          {message.text}
        </p>
      )}
    </section>
  );
}

function Orders({
  orders,
  live,
  account,
  environment,
  syncing,
  onSync,
  onChanged,
  onRefused,
}: {
  orders: BrokerOrder[];
  live: boolean;
  account: string | null;
  environment: "paper" | "live";
  syncing: boolean;
  onSync: () => Promise<void>;
  onChanged: (order: BrokerOrder) => void;
  onRefused: () => Promise<void>;
}) {
  const [working, setWorking] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const [message, setMessage] = useState<Message | null>(null);
  const passwordField = useRef<HTMLInputElement>(null);
  // Unknown orders first, then those waiting on IBKR's warnings, then proposals;
  // the sort is stable, so the server's order holds within each group.
  const attention = orders
    .filter((o) => attentionRank[o.status] !== undefined)
    .sort((a, b) => attentionRank[a.status] - attentionRank[b.status]);
  const recent = orders.filter((o) => attentionRank[o.status] === undefined).slice(0, 12);

  useEffect(() => {
    if (confirming) passwordField.current?.focus();
  }, [confirming]);

  function back() {
    setConfirming(null);
    setPassword("");
  }

  async function act(order: BrokerOrder, action: "approve" | "dismiss" | "cancel") {
    const confirmWarnings = order.status === "awaiting_confirmation";
    const orderLive = live || order.environment === "live";
    // An approval is pinned to the account and environment the owner saw; a live
    // one also carries the owner's password, which is dropped from state at once.
    const body: Record<string, unknown> =
      action === "approve"
        ? {
            expected_account_id: order.account_id ?? account,
            expected_environment: order.environment ?? environment,
            confirm_warnings: confirmWarnings,
            ...(orderLive ? { password } : {}),
          }
        : {};
    setPassword("");
    setWorking(order.id);
    setMessage(null);
    try {
      const updated = await api<BrokerOrder>(
        "broker/orders/" + encodeURIComponent(order.id) + "/" + action,
        body,
      );
      onChanged(updated);
      setConfirming(null);
      const ibkrWarnings = updated.warnings?.length ?? 0;
      setMessage({
        kind: "ok",
        text:
          action === "approve"
            ? updated.status === "awaiting_confirmation"
              ? "IBKR asked to confirm " +
                plural(ibkrWarnings, "warning", "warnings") +
                " before it accepts " +
                orderWords(order) +
                ". Nothing was sent; read them below."
              : updated.status === "submitted" ||
                  updated.status === "partially_filled" ||
                  updated.status === "filled"
                ? "Sent " +
                  orderWords(order) +
                  " to IBKR" +
                  (updated.broker_order_id
                    ? " as broker order " + updated.broker_order_id
                    : "") +
                  "."
                : orderWords(order) +
                  " is now " +
                  (statusNames[updated.status] ?? updated.status) +
                  "."
            : action === "dismiss"
              ? "Dismissed " + orderWords(order) + "; nothing was sent."
              : "Cancellation of " +
                orderWords(order) +
                " requested at IBKR. It shows Cancelling until Check at IBKR confirms it.",
      });
    } catch (e) {
      setConfirming(null);
      setMessage({
        kind: "error",
        text: plain(e, "IBKR did not accept this request."),
      });
      // The server may have moved the order (to unknown or rejected, say).
      await onRefused();
    } finally {
      setWorking(null);
    }
  }

  function checkButton(primary: boolean) {
    return (
      <button
        type="button"
        className={primary ? "primary" : undefined}
        disabled={syncing || working !== null}
        onClick={() => void onSync()}
      >
        {syncing ? "Checking…" : "Check at IBKR"}
      </button>
    );
  }

  function head(order: BrokerOrder, pillClass: string) {
    return (
      <div className="broker-order-head">
        <span className={"bot-side " + (order.side === "SELL" ? "sell" : "buy")}>
          {order.side === "SELL" ? "Sell" : "Buy"}
        </span>
        <strong>
          {qty(order.quantity)} {order.symbol}
        </strong>
        <span className={"bot-pill" + (pillClass ? " " + pillClass : "")}>
          {statusNames[order.status] ?? order.status}
        </span>
      </div>
    );
  }

  return (
    <>
      <section className="bot-section" aria-labelledby="broker-pending-title">
        <h3 id="broker-pending-title">Pending approvals</h3>
        {message && (
          <p
            className={message.kind === "error" ? "broker-alert" : "broker-ok"}
            role={message.kind === "error" ? "alert" : "status"}
          >
            {message.text}
          </p>
        )}
        {attention.length ? (
          <ul className="broker-orders" aria-label="Pending approvals">
            {attention.map((order) => {
              const orderLive = live || order.environment === "live";
              const busy = working === order.id;
              const warnings = order.preflight_warnings ?? [];
              const unknown = order.status === "unknown";
              const awaiting = order.status === "awaiting_confirmation";
              const ibkrWarnings = order.warnings ?? [];
              return (
                <li key={order.id} className="broker-order">
                  {head(order, unknown ? "breaker-halt" : awaiting ? "stale" : "")}
                  <p className="broker-order-line">
                    {priceWords(order)} · Est. notional{" "}
                    {money(order.estimated_notional, order.currency)}
                  </p>
                  <p className="broker-order-line">{pinWords(order, account, environment)}</p>
                  <p className="bot-note">
                    Client order ID {order.c_oid || "—"}
                    {order.note ? " · " + order.note : ""}
                  </p>
                  {unknown ? (
                    <>
                      <p className="broker-alert">
                        IBKR may already hold this order, so it cannot be approved or dismissed
                        here. Check its status at IBKR before doing anything else.
                        {order.last_error ? " Last error: " + order.last_error : ""}
                      </p>
                      <div className="bot-actions">{checkButton(true)}</div>
                    </>
                  ) : (
                    <>
                      {awaiting && (
                        <div className="broker-ibkr-warnings">
                          <p className="broker-notice">
                            IBKR asked you to confirm{" "}
                            {ibkrWarnings.length
                              ? plural(ibkrWarnings.length, "warning", "warnings")
                              : "its warnings"}{" "}
                            before it accepts this order. Nothing has been sent yet.
                          </p>
                          {ibkrWarnings.length > 0 && (
                            <ul className="broker-warnings" aria-label="IBKR warnings">
                              {ibkrWarnings.map((line, index) => (
                                <li key={index}>{line}</li>
                              ))}
                            </ul>
                          )}
                        </div>
                      )}
                      {warnings.length > 0 && (
                        <ul className="broker-warnings" aria-label="Safety checks">
                          {warnings.map((line, index) => (
                            <li key={index}>{line}</li>
                          ))}
                        </ul>
                      )}
                      {order.last_error && (
                        <p className="broker-alert">Last attempt: {order.last_error}</p>
                      )}
                      {confirming === order.id ? (
                        <form
                          className="broker-confirm"
                          aria-label={"Live send of " + orderWords(order)}
                          onSubmit={(event) => {
                            event.preventDefault();
                            if (password) void act(order, "approve");
                          }}
                        >
                          <p>
                            Live account {order.account_id || account || ""}: this sends a
                            real-money order to IBKR
                            {awaiting ? " and confirms IBKR's warnings" : ""}.
                          </p>
                          <label className="field">
                            <span>Quantara password</span>
                            <input
                              ref={passwordField}
                              type="password"
                              name="password"
                              required
                              maxLength={200}
                              autoComplete="current-password"
                              value={password}
                              onChange={(event) => setPassword(event.target.value)}
                            />
                          </label>
                          <div className="bot-actions">
                            <button type="submit" className="primary" disabled={busy || !password}>
                              Confirm live send
                            </button>
                            <button type="button" disabled={busy} onClick={back}>
                              Back
                            </button>
                          </div>
                        </form>
                      ) : (
                        <div className="bot-actions">
                          <button
                            type="button"
                            className="primary"
                            disabled={busy || working !== null}
                            onClick={() => {
                              if (orderLive) {
                                setPassword("");
                                setConfirming(order.id);
                              } else void act(order, "approve");
                            }}
                          >
                            {awaiting ? "Confirm IBKR warnings & send" : "Approve & send"}
                          </button>
                          <button
                            type="button"
                            disabled={busy || working !== null}
                            onClick={() => void act(order, "dismiss")}
                          >
                            Dismiss
                          </button>
                        </div>
                      )}
                    </>
                  )}
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="bot-callout">No orders are waiting for approval.</p>
        )}
      </section>

      {recent.length > 0 && (
        <section className="bot-section" aria-labelledby="broker-recent-title">
          <h3 id="broker-recent-title">Recent orders</h3>
          <ul className="broker-orders" aria-label="Recent orders">
            {recent.map((order) => (
              <li key={order.id} className="broker-order">
                {head(
                  order,
                  order.status === "rejected"
                    ? "breaker-halt"
                    : order.status === "cancelling" || order.status === "submitting"
                      ? "stale"
                      : "",
                )}
                <p className="broker-order-line">
                  {priceWords(order)}
                  {order.broker_order_id ? " · Broker order " + order.broker_order_id : ""}
                  {order.broker_status ? " · IBKR status " + order.broker_status : ""}
                </p>
                {(finite(order.filled_qty) && order.filled_qty > 0) ||
                finite(order.avg_fill_price) ||
                finite(order.shortfall_bps) ? (
                  <p className="broker-order-line">{fillWords(order)}</p>
                ) : null}
                {order.status === "rejected" && order.last_error && (
                  <p className="broker-alert">IBKR refused it: {order.last_error}</p>
                )}
                {order.status === "cancelling" && (
                  <p className="bot-note">
                    Cancellation requested; IBKR has not confirmed it yet.
                  </p>
                )}
                {cancellable(order.status) && (
                  <div className="bot-actions">
                    <button
                      type="button"
                      disabled={working !== null}
                      onClick={() => void act(order, "cancel")}
                    >
                      Cancel order
                    </button>
                  </div>
                )}
                {order.status === "cancelling" && (
                  <div className="bot-actions">{checkButton(false)}</div>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
