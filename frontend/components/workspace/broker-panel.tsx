"use client";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api } from "@/lib/client";

/**
 * Interactive Brokers (Canada) through the local Client Portal Gateway.
 *
 * Collapsed by default, so `#bot` makes no broker calls until the owner opens
 * it. Every figure is what the API returned (`broker/snapshot`, which reads
 * the gateway); nothing here computes a balance or decides to trade. An order
 * is only ever proposed, then sent when the owner approves it; a live
 * (real-money) account needs a second, explicit confirmation.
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
  last_error?: string | null;
  broker_order_id?: string | null;
  broker_status?: string | null;
  environment?: string;
  account_id?: string | null;
  created_at?: string;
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
  submitting: "Sending",
  submitted: "Submitted",
  cancelled: "Cancelled",
  dismissed: "Dismissed",
};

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
      setSnap((current) => (current ? { ...current, config: result.config } : current));
      const cancelled = result.cancelled_broker_orders?.length ?? 0;
      const problems = result.cancel_errors ?? [];
      setNotice({
        kind: "ok",
        text: result.kill_switch
          ? "Broker kill switch engaged. " +
            cancelled +
            (cancelled === 1 ? " open buy order" : " open buy orders") +
            " cancelled at IBKR." +
            (problems.length ? " " + problems.join(" ") : "")
          : "Broker kill switch released. New buys may be approved within the safety caps.",
      });
    } catch (e) {
      setNotice({ kind: "error", text: plain(e, "The kill switch could not be changed.") });
    } finally {
      setKillBusy(false);
    }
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

      <ProposeForm onProposed={replaceOrder} />

      <Orders
        orders={snap.orders ?? []}
        live={live}
        account={config.account_id}
        onChanged={replaceOrder}
        onRefused={reloadOrders}
      />
    </div>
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
  onChanged,
  onRefused,
}: {
  orders: BrokerOrder[];
  live: boolean;
  account: string | null;
  onChanged: (order: BrokerOrder) => void;
  onRefused: () => Promise<void>;
}) {
  const [working, setWorking] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [message, setMessage] = useState<Message | null>(null);
  const back = useRef<HTMLButtonElement>(null);
  const pending = orders.filter((o) => o.status === "pending_approval");
  const recent = orders.filter((o) => o.status !== "pending_approval").slice(0, 12);

  useEffect(() => {
    if (confirming) back.current?.focus();
  }, [confirming]);

  async function act(order: BrokerOrder, action: "approve" | "dismiss" | "cancel") {
    setWorking(order.id);
    setMessage(null);
    try {
      const updated = await api<BrokerOrder>(
        "broker/orders/" + encodeURIComponent(order.id) + "/" + action,
        {},
      );
      onChanged(updated);
      setConfirming(null);
      setMessage({
        kind: "ok",
        text:
          action === "approve"
            ? "Sent " +
              orderWords(order) +
              " to IBKR" +
              (updated.broker_order_id ? " as broker order " + updated.broker_order_id : "") +
              "."
            : action === "dismiss"
              ? "Dismissed " + orderWords(order) + "; nothing was sent."
              : "Cancelled " + orderWords(order) + " at IBKR.",
      });
    } catch (e) {
      setConfirming(null);
      setMessage({
        kind: "error",
        text: plain(e, "IBKR did not accept this request."),
      });
      await onRefused();
    } finally {
      setWorking(null);
    }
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
        {pending.length ? (
          <ul className="broker-orders" aria-label="Pending approvals">
            {pending.map((order) => {
              const orderLive = live || order.environment === "live";
              const busy = working === order.id;
              const warnings = order.preflight_warnings ?? [];
              return (
                <li key={order.id} className="broker-order">
                  <div className="broker-order-head">
                    <span className={"bot-side " + (order.side === "SELL" ? "sell" : "buy")}>
                      {order.side === "SELL" ? "Sell" : "Buy"}
                    </span>
                    <strong>
                      {qty(order.quantity)} {order.symbol}
                    </strong>
                    <span className="bot-pill">Pending approval</span>
                  </div>
                  <p className="broker-order-line">
                    {priceWords(order)} · Est. notional{" "}
                    {money(order.estimated_notional, order.currency)}
                  </p>
                  <p className="bot-note">
                    Client order ID {order.c_oid || "—"}
                    {order.note ? " · " + order.note : ""}
                  </p>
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
                    <div
                      className="broker-confirm"
                      role="group"
                      aria-label={"Live send of " + orderWords(order)}
                    >
                      <p>
                        Live account {order.account_id || account || ""}: this sends a
                        real-money order to IBKR.
                      </p>
                      <div className="bot-actions">
                        <button
                          type="button"
                          className="primary"
                          disabled={busy}
                          onClick={() => void act(order, "approve")}
                        >
                          Confirm live send
                        </button>
                        <button
                          type="button"
                          ref={back}
                          disabled={busy}
                          onClick={() => setConfirming(null)}
                        >
                          Back
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="bot-actions">
                      <button
                        type="button"
                        className="primary"
                        disabled={busy || working !== null}
                        onClick={() =>
                          orderLive ? setConfirming(order.id) : void act(order, "approve")
                        }
                      >
                        {"Approve & send"}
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
                <div className="broker-order-head">
                  <span className={"bot-side " + (order.side === "SELL" ? "sell" : "buy")}>
                    {order.side === "SELL" ? "Sell" : "Buy"}
                  </span>
                  <strong>
                    {qty(order.quantity)} {order.symbol}
                  </strong>
                  <span className="bot-pill">
                    {statusNames[order.status] ?? order.status}
                  </span>
                </div>
                <p className="broker-order-line">
                  {priceWords(order)}
                  {order.broker_order_id ? " · Broker order " + order.broker_order_id : ""}
                  {order.broker_status ? " · IBKR status " + order.broker_status : ""}
                </p>
                {order.status === "submitted" && order.broker_order_id && (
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
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
