"use client";
import { useCallback, useEffect, useId, useState, type FormEvent } from "react";
import { api } from "@/lib/client";
import type { components } from "@/lib/api-types";
import { problemText } from "@/lib/routines";
import { useWorkspace } from "./workspace-provider";

type Monitor = components["schemas"]["MonitorView"];
type Check = components["schemas"]["MonitorCheck"];
type Kind = Monitor["kind"];
type NotifyMode = Monitor["notify_mode"];

const kinds: {
  id: Kind;
  name: string;
  threshold: string;
  start: string;
  help: string;
  needsDataset?: boolean;
  /** The dataset is a scope that may be left out (the newest saved history is used). */
  optionalDataset?: boolean;
  needsPortfolio?: boolean;
  hasSymbols?: boolean;
  defaultSchedule: number;
}[] = [
  {
    id: "correlation_threshold",
    name: "Correlation",
    threshold: "Average correlation above",
    start: "0.8",
    help: "Between 0 and 1. Needs at least two symbols if you name any.",
    needsDataset: true,
    hasSymbols: true,
    defaultSchedule: 60,
  },
  {
    id: "volatility_regime",
    name: "Volatility regime",
    threshold: "Volatility percentile above",
    start: "75",
    help: "Between 0 and 100.",
    needsDataset: true,
    hasSymbols: true,
    defaultSchedule: 60,
  },
  {
    id: "cointegration_zscore",
    name: "Cointegration",
    threshold: "Spread z-score beyond ±",
    start: "2",
    help: "Needs exactly two symbols.",
    needsDataset: true,
    hasSymbols: true,
    defaultSchedule: 60,
  },
  {
    id: "dataset_freshness",
    name: "Dataset freshness",
    threshold: "Max age in days",
    start: "3",
    help: "Alerts when the latest recorded bar is this many days old.",
    needsDataset: true,
    defaultSchedule: 60,
  },
  {
    id: "portfolio_concentration",
    name: "Portfolio concentration",
    threshold: "Single-position limit (%)",
    start: "35",
    help: "Alerts when one holding reaches this share of portfolio value.",
    needsPortfolio: true,
    defaultSchedule: 60,
  },
  {
    id: "job_watcher",
    name: "Research job watcher",
    threshold: "Stale dataset limit (days)",
    start: "7",
    help: "Watches failed or finished backtests, simulations and stale histories.",
    defaultSchedule: 60,
  },
  {
    id: "anomaly_summary",
    name: "Anomaly summary",
    threshold: "False discovery rate (q)",
    start: "0.10",
    help: "Above 0 and up to 0.5. A read-only Benjamini-Hochberg scan of the latest bar.",
    optionalDataset: true,
    hasSymbols: true,
    defaultSchedule: 60,
  },
];

const scheduleOptions = [
  { value: 15, label: "Every 15 min" },
  { value: 60, label: "Every hour" },
  { value: 360, label: "Every 6 hours" },
  { value: 1440, label: "Once a day" },
];

const kindName = (kind: Kind) => kinds.find((k) => k.id === kind)?.name ?? kind;

function rule(m: Monitor) {
  if (m.kind === "correlation_threshold")
    return `Alert at correlation ${m.threshold} or higher`;
  if (m.kind === "volatility_regime")
    return `Alert at the ${m.threshold}th percentile or higher`;
  if (m.kind === "cointegration_zscore")
    return `Alert when the z-score passes ±${m.threshold}`;
  if (m.kind === "dataset_freshness")
    return `Alert when data is ${m.threshold}d+ old`;
  if (m.kind === "portfolio_concentration")
    return `Alert at ${m.threshold}%+ in one holding`;
  if (m.kind === "anomaly_summary")
    return `Alert when findings survive FDR q = ${m.threshold}`;
  return `Watch jobs & ${m.threshold}d+ stale data`;
}

function scheduleLabel(minutes?: number) {
  if (!minutes) return "Every hour";
  if (minutes < 60) return `Every ${minutes}m`;
  if (minutes === 60) return "Every hour";
  if (minutes % 1440 === 0) {
    const d = minutes / 1440;
    return d === 1 ? "Daily" : `Every ${d}d`;
  }
  if (minutes % 60 === 0) return `Every ${minutes / 60}h`;
  return `Every ${minutes}m`;
}

function number(value: number | null | undefined) {
  return typeof value === "number"
    ? value.toLocaleString("en", { maximumFractionDigits: 2 })
    : "Not yet";
}

function when(value?: string | null) {
  const at = value ? new Date(value) : null;
  if (!at || Number.isNaN(at.getTime())) return null;
  return (
    <time dateTime={at.toISOString()}>
      {at.toLocaleString(undefined, {
        month: "short",
        day: "numeric",
        hour: "numeric",
        minute: "2-digit",
      })}
    </time>
  );
}

function useMonitors() {
  const [monitors, setMonitors] = useState<Monitor[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const load = useCallback(async () => {
    setLoadError("");
    try {
      const list = await api<Monitor[]>("companion/monitors");
      if (!Array.isArray(list))
        throw new Error("The server sent something unexpected.");
      setMonitors(list);
    } catch (e) {
      setLoadError(
        e instanceof Error ? problemText(e.message) : "Could not load.",
      );
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);
  return { monitors, setMonitors, loadError, load };
}

function MonitorCard({
  monitor,
  onChange,
  onRemoved,
}: {
  monitor: Monitor;
  onChange: (next: Monitor) => void;
  onRemoved: (id: string) => void;
}) {
  const { datasets, portfolios, agent, navigate } = useWorkspace();
  const [working, setWorking] = useState<
    "" | "check" | "toggle" | "remove" | "save"
  >("");
  const [outcome, setOutcome] = useState<Check | null>(null);
  const [problem, setProblem] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [editing, setEditing] = useState(false);
  const [editThreshold, setEditThreshold] = useState(String(monitor.threshold));
  const [editSchedule, setEditSchedule] = useState(
    monitor.schedule_minutes ?? 60,
  );
  const [editNotify, setEditNotify] = useState<NotifyMode>(
    monitor.notify_mode ?? "timeline",
  );
  const [editQuiet, setEditQuiet] = useState(
    monitor.respect_quiet_hours ?? true,
  );

  const dataset = datasets.find((d) => d.id === monitor.dataset_id);
  const portfolio = portfolios.find((p) => p.id === monitor.portfolio_id);
  const scopeLabel =
    monitor.kind === "portfolio_concentration"
      ? (portfolio?.name ?? "Portfolio")
      : monitor.kind === "job_watcher"
        ? (dataset?.name ?? "All jobs & histories")
        : monitor.kind === "anomaly_summary"
          ? (dataset?.name ?? "Newest saved history")
          : (dataset?.name ?? "Unknown history");
  const trace = monitor.trace ?? [];

  async function run<T>(
    kind: "check" | "toggle" | "remove" | "save",
    action: () => Promise<T>,
    done: (value: T) => void,
  ) {
    setWorking(kind);
    setProblem("");
    setOutcome(null);
    try {
      done(await action());
    } catch (e) {
      setProblem(
        e instanceof Error ? problemText(e.message) : "That did not work.",
      );
    } finally {
      setWorking("");
    }
  }

  const check = () =>
    run(
      "check",
      () => api<Check>("companion/monitors/" + monitor.id + "/check", {}),
      (result) => {
        onChange(result.monitor);
        setOutcome(result);
        if (result.entry) {
          agent.acknowledge(result.entry.id);
          void agent.refresh().catch(() => undefined);
        }
      },
    );
  const toggle = (enabled: boolean) =>
    run(
      "toggle",
      () =>
        api<Monitor>("companion/monitors/" + monitor.id, { enabled }, "PUT"),
      onChange,
    );
  const saveEdit = (event: FormEvent) => {
    event.preventDefault();
    void run(
      "save",
      () =>
        api<Monitor>(
          "companion/monitors/" + monitor.id,
          {
            threshold: Number(editThreshold),
            schedule_minutes: editSchedule,
            notify_mode: editNotify,
            respect_quiet_hours: editQuiet,
          },
          "PUT",
        ),
      (updated) => {
        onChange(updated);
        setEditing(false);
      },
    );
  };
  const remove = () =>
    run(
      "remove",
      () => api("companion/monitors/" + monitor.id, undefined, "DELETE"),
      () => onRemoved(monitor.id),
    );

  function show(id: number) {
    navigate("today");
    setTimeout(() => {
      const card = document.getElementById("entry-" + id);
      card?.scrollIntoView({ block: "center" });
      card?.focus({ preventScroll: true });
    }, 120);
  }

  return (
    <li className="server-card monitor-card" data-enabled={monitor.enabled}>
      <div className="server-head">
        <div>
          <h3>{monitor.name}</h3>
          <p className="server-url">
            {kindName(monitor.kind)} · {scopeLabel}
            {monitor.symbols?.length ? " · " + monitor.symbols.join(", ") : ""}
          </p>
        </div>
        <label className="switch">
          <input
            type="checkbox"
            role="switch"
            checked={monitor.enabled}
            disabled={working !== ""}
            aria-label={monitor.name}
            onChange={(e) => void toggle(e.target.checked)}
          />
          <span aria-hidden="true">{monitor.enabled ? "On" : "Off"}</span>
        </label>
      </div>
      <div className="server-facts">
        <span
          className="status-pill"
          data-status={
            monitor.status === "Triggered"
              ? "triggered"
              : monitor.status === "Unavailable"
                ? "error"
                : monitor.status === "Paused"
                  ? "untested"
                  : "connected"
          }
        >
          <i aria-hidden="true" />
          {monitor.status}
        </span>
        <span className="soft-pill">{rule(monitor)}</span>
        <span className="soft-pill">
          {scheduleLabel(monitor.schedule_minutes)}
        </span>
        {monitor.notify_mode === "silent" && (
          <span className="soft-pill">Silent</span>
        )}
        {monitor.stale_data && <span className="soft-pill">Stale data</span>}
        <span className="soft-pill">
          Last value {number(monitor.last_value)}
        </span>
        {monitor.last_checked_at && (
          <span className="server-when">
            Checked {when(monitor.last_checked_at)}
          </span>
        )}
        {monitor.enabled && monitor.next_check_at && (
          <span className="server-when">
            Next {when(monitor.next_check_at)}
          </span>
        )}
      </div>
      {monitor.status === "Unavailable" && monitor.last_error && (
        <p className="form-problem">{monitor.last_error}</p>
      )}
      {editing && (
        <form className="monitor-edit" onSubmit={saveEdit}>
          <label>
            Threshold
            <input
              type="number"
              step="any"
              min={0}
              value={editThreshold}
              onChange={(e) => setEditThreshold(e.target.value)}
              required
            />
          </label>
          <label>
            Schedule
            <select
              value={editSchedule}
              onChange={(e) => setEditSchedule(Number(e.target.value))}
            >
              {scheduleOptions.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </label>
          <label>
            Notifications
            <select
              value={editNotify}
              onChange={(e) => setEditNotify(e.target.value as NotifyMode)}
            >
              <option value="timeline">Post to Today</option>
              <option value="silent">Silent trace only</option>
            </select>
          </label>
          <label className="monitor-check-opt">
            <input
              type="checkbox"
              checked={editQuiet}
              onChange={(e) => setEditQuiet(e.target.checked)}
            />
            Respect quiet hours
          </label>
          <div className="button-row">
            <button className="primary" type="submit" disabled={working !== ""}>
              {working === "save" ? "Saving…" : "Save"}
            </button>
            <button type="button" onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        </form>
      )}
      <div className="server-actions">
        <button
          type="button"
          disabled={working !== ""}
          onClick={() => void check()}
        >
          {working === "check" ? "Checking…" : "Check now"}
          <span className="sr-only"> {monitor.name}</span>
        </button>
        <button
          type="button"
          disabled={working !== ""}
          onClick={() => setEditing((v) => !v)}
        >
          {editing ? "Close edit" : "Edit"}
          <span className="sr-only"> {monitor.name}</span>
        </button>
        {confirm ? (
          <>
            <button
              type="button"
              className="danger"
              disabled={working !== ""}
              onClick={() => void remove()}
            >
              Yes, remove
              <span className="sr-only"> {monitor.name}</span>
            </button>
            <button type="button" onClick={() => setConfirm(false)}>
              Keep
            </button>
          </>
        ) : (
          <button
            type="button"
            disabled={working !== ""}
            onClick={() => setConfirm(true)}
          >
            Remove
            <span className="sr-only"> {monitor.name}</span>
          </button>
        )}
      </div>
      {trace.length > 0 && (
        <details className="monitor-trace">
          <summary>Activity trace ({trace.length})</summary>
          <ul>
            {[...trace].reverse().map((item, idx) => (
              <li key={item.at + "-" + idx}>
                <span className="trace-when">{when(item.at)}</span>{" "}
                <strong>{item.outcome}</strong>: {item.summary}
                {item.stale_data ? " (stale data)" : ""}
              </li>
            ))}
          </ul>
        </details>
      )}
      <p className="server-note" role="status">
        {problem ? (
          <span className="form-problem">{problem}</span>
        ) : outcome ? (
          outcome.entry ? (
            <>
              <strong>Alert posted.</strong>{" "}
              <button
                type="button"
                className="link-button"
                onClick={() => show(outcome.entry!.id)}
              >
                Show on Today
              </button>
            </>
          ) : (
            <>
              <strong>Nothing to report.</strong> The value is{" "}
              {number(outcome.monitor.last_value)}, or nothing changed since the
              last alert.
            </>
          )
        ) : (
          ""
        )}
      </p>
    </li>
  );
}

function AddMonitor({ onAdded }: { onAdded: (monitor: Monitor) => void }) {
  const id = useId();
  const { datasets, portfolios, selectedDataset, selectedPortfolio } =
    useWorkspace();
  const [kind, setKind] = useState<Kind>("correlation_threshold");
  const [name, setName] = useState("");
  const [datasetId, setDatasetId] = useState("");
  const [portfolioId, setPortfolioId] = useState("");
  const [threshold, setThreshold] = useState("0.8");
  const [symbols, setSymbols] = useState("");
  const [schedule, setSchedule] = useState(60);
  const [notifyMode, setNotifyMode] = useState<NotifyMode>("timeline");
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState("");
  const [done, setDone] = useState("");
  const info = kinds.find((k) => k.id === kind)!;
  const optionalScope = kind === "job_watcher" || Boolean(info.optionalDataset);
  const chosenDataset = datasetId || selectedDataset || datasets[0]?.id || "";
  const chosenPortfolio =
    portfolioId || selectedPortfolio || portfolios[0]?.id || "";
  const canSubmit = info.needsDataset
    ? Boolean(chosenDataset)
    : info.needsPortfolio
      ? Boolean(chosenPortfolio)
      : true;

  function pick(next: Kind) {
    const nextInfo = kinds.find((k) => k.id === next)!;
    setKind(next);
    setThreshold(nextInfo.start);
    setSchedule(nextInfo.defaultSchedule);
    setProblem("");
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setProblem("");
    setDone("");
    try {
      const list = symbols
        .toUpperCase()
        .split(/[\s,]+/)
        .filter(Boolean);
      const body: Record<string, unknown> = {
        name: name.trim() || info.name + " monitor",
        kind,
        threshold: Number(threshold),
      };
      if (schedule !== info.defaultSchedule) body.schedule_minutes = schedule;
      if (notifyMode !== "timeline") body.notify_mode = notifyMode;
      if (info.needsDataset) body.dataset_id = chosenDataset;
      else if (optionalScope && datasetId) body.dataset_id = datasetId;
      if (info.needsPortfolio) body.portfolio_id = chosenPortfolio;
      if (info.hasSymbols && list.length) body.symbols = list;
      const added = await api<Monitor>("companion/monitors", body);
      onAdded(added);
      setName("");
      setSymbols("");
      setDone("Added.");
    } catch (e) {
      setProblem(
        e instanceof Error ? problemText(e.message) : "It could not be added.",
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="settings-form add-server" onSubmit={submit}>
      <fieldset disabled={saving}>
        <legend className="settings-legend">Add a monitor</legend>
        <div className="field">
          <label htmlFor={id + "-kind"}>What to watch</label>
          <select
            id={id + "-kind"}
            value={kind}
            onChange={(e) => pick(e.target.value as Kind)}
          >
            {kinds.map((k) => (
              <option key={k.id} value={k.id}>
                {k.name}
              </option>
            ))}
          </select>
        </div>
        {info.needsDataset && !datasets.length && (
          <p className="quiet-note">
            Add a price history first, or switch to Research job watcher.
          </p>
        )}
        {info.needsPortfolio && !portfolios.length && (
          <p className="quiet-note">
            Create a portfolio first, or switch to another watch.
          </p>
        )}
        {(info.needsDataset || optionalScope) && (
          <div className="field">
            <label htmlFor={id + "-dataset"}>
              {optionalScope
                ? "Price history scope (optional)"
                : "Price history"}
            </label>
            <select
              id={id + "-dataset"}
              value={optionalScope ? datasetId : chosenDataset}
              onChange={(e) => setDatasetId(e.target.value)}
            >
              {optionalScope && (
                <option value="">
                  {kind === "job_watcher"
                    ? "All price histories"
                    : "Newest saved history"}
                </option>
              )}
              {datasets.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name}
                </option>
              ))}
            </select>
          </div>
        )}
        {info.needsPortfolio && (
          <div className="field">
            <label htmlFor={id + "-portfolio"}>Portfolio</label>
            <select
              id={id + "-portfolio"}
              value={chosenPortfolio}
              onChange={(e) => setPortfolioId(e.target.value)}
            >
              {portfolios.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </div>
        )}
        <div className="field">
          <label htmlFor={id + "-threshold"}>{info.threshold}</label>
          <input
            id={id + "-threshold"}
            type="number"
            inputMode="decimal"
            step="any"
            min={0}
            value={threshold}
            onChange={(e) => setThreshold(e.target.value)}
            required
            aria-describedby={id + "-threshold-help"}
          />
          <small id={id + "-threshold-help"}>{info.help}</small>
        </div>
        {info.hasSymbols && (
          <div className="field">
            <label htmlFor={id + "-symbols"}>Symbols (optional)</label>
            <input
              id={id + "-symbols"}
              value={symbols}
              onChange={(e) => setSymbols(e.target.value)}
              placeholder={
                kind === "cointegration_zscore"
                  ? "AAPL, MSFT"
                  : "All in history"
              }
              required={kind === "cointegration_zscore"}
              autoComplete="off"
              spellCheck={false}
            />
            <small>
              {kind === "cointegration_zscore"
                ? "Two symbols, comma separated."
                : "Comma separated."}
            </small>
          </div>
        )}
        <div className="field">
          <label htmlFor={id + "-schedule"}>Check schedule</label>
          <select
            id={id + "-schedule"}
            value={schedule}
            onChange={(e) => setSchedule(Number(e.target.value))}
          >
            {scheduleOptions.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor={id + "-notify"}>Notifications</label>
          <select
            id={id + "-notify"}
            value={notifyMode}
            onChange={(e) => setNotifyMode(e.target.value as NotifyMode)}
          >
            <option value="timeline">Post to Today</option>
            <option value="silent">Silent trace only</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor={id + "-name"}>Name (optional)</label>
          <input
            id={id + "-name"}
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={80}
            autoComplete="off"
          />
        </div>
      </fieldset>
      <div className="button-row">
        <button
          className="primary"
          type="submit"
          disabled={saving || !canSubmit}
        >
          {saving ? "Adding…" : "Add monitor"}
        </button>
      </div>
      <p className="form-problem" role="alert">
        {problem}
      </p>
      <p className="form-saved" role="status">
        {done}
      </p>
    </form>
  );
}

/** Standing background checks: the marmot tells you when a watched condition trips. */
export function MonitorsSettings() {
  const { monitors, setMonitors, loadError, load } = useMonitors();
  return (
    <section className="settings-block" aria-labelledby="settings-monitors">
      <div className="settings-label">
        <h2 id="settings-monitors">Statistical monitors</h2>
        <p>
          I check these in the background and tell you when something changes.
        </p>
      </div>
      <div className="settings-body">
        {!monitors ? (
          loadError ? (
            <div className="load-problem" role="alert">
              <p>I couldn’t load your monitors. {loadError}</p>
              <button type="button" onClick={() => void load()}>
                Try again
              </button>
            </div>
          ) : (
            <p className="quiet-note" role="status">
              Loading…
            </p>
          )
        ) : (
          <>
            {monitors.length > 0 ? (
              <ul className="server-list" aria-label="Monitors">
                {monitors.map((m) => (
                  <MonitorCard
                    key={m.id}
                    monitor={m}
                    onChange={(next) =>
                      setMonitors((list) =>
                        (list ?? []).map((x) => (x.id === next.id ? next : x)),
                      )
                    }
                    onRemoved={(id) =>
                      setMonitors((list) =>
                        (list ?? []).filter((x) => x.id !== id),
                      )
                    }
                  />
                ))}
              </ul>
            ) : (
              <p className="quiet-note">No monitors yet.</p>
            )}
            <AddMonitor
              onAdded={(added) =>
                setMonitors((list) => [
                  ...(list ?? []).filter((x) => x.id !== added.id),
                  added,
                ])
              }
            />
          </>
        )}
      </div>
    </section>
  );
}
