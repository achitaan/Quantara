"use client";
import { useCallback, useEffect, useId, useState, type FormEvent } from "react";
import { api } from "@/lib/client";
import type { components } from "@/lib/api-types";
import { problemText } from "@/lib/routines";
import { useWorkspace } from "./workspace-provider";

type Monitor = components["schemas"]["MonitorView"];
type Check = components["schemas"]["MonitorCheck"];
type Kind = Monitor["kind"];

const kinds: {
  id: Kind;
  name: string;
  threshold: string;
  start: string;
  help: string;
}[] = [
  {
    id: "correlation_threshold",
    name: "Correlation",
    threshold: "Average correlation above",
    start: "0.8",
    help: "Between 0 and 1. Needs at least two symbols if you name any.",
  },
  {
    id: "volatility_regime",
    name: "Volatility regime",
    threshold: "Volatility percentile above",
    start: "75",
    help: "Between 0 and 100.",
  },
  {
    id: "cointegration_zscore",
    name: "Cointegration",
    threshold: "Spread z-score beyond ±",
    start: "2",
    help: "Needs exactly two symbols.",
  },
];
const kindName = (kind: Kind) => kinds.find((k) => k.id === kind)?.name ?? kind;

function rule(m: Monitor) {
  if (m.kind === "correlation_threshold")
    return `Alert at correlation ${m.threshold} or higher`;
  if (m.kind === "volatility_regime")
    return `Alert at the ${m.threshold}th percentile or higher`;
  return `Alert when the z-score passes ±${m.threshold}`;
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
  const { datasets, agent, navigate } = useWorkspace();
  const [working, setWorking] = useState<"" | "check" | "toggle" | "remove">(
    "",
  );
  const [outcome, setOutcome] = useState<Check | null>(null);
  const [problem, setProblem] = useState("");
  const [confirm, setConfirm] = useState(false);
  const dataset = datasets.find((d) => d.id === monitor.dataset_id);

  async function run<T>(
    kind: "check" | "toggle" | "remove",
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
            {kindName(monitor.kind)} · {dataset?.name ?? "Unknown history"}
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
          Last value {number(monitor.last_value)}
        </span>
        {monitor.last_checked_at && (
          <span className="server-when">
            Checked {when(monitor.last_checked_at)}
          </span>
        )}
      </div>
      {monitor.status === "Unavailable" && monitor.last_error && (
        <p className="form-problem">{monitor.last_error}</p>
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
              {number(outcome.monitor.last_value)}, or I already told you today.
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
  const { datasets, selectedDataset } = useWorkspace();
  const [kind, setKind] = useState<Kind>("correlation_threshold");
  const [name, setName] = useState("");
  const [datasetId, setDatasetId] = useState("");
  const [threshold, setThreshold] = useState("0.8");
  const [symbols, setSymbols] = useState("");
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState("");
  const [done, setDone] = useState("");
  const info = kinds.find((k) => k.id === kind)!;
  const chosen = datasetId || selectedDataset || datasets[0]?.id || "";

  function pick(next: Kind) {
    setKind(next);
    setThreshold(kinds.find((k) => k.id === next)!.start);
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
        dataset_id: chosen,
        threshold: Number(threshold),
      };
      if (list.length) body.symbols = list;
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

  if (!datasets.length)
    return (
      <p className="quiet-note">
        Add a price history first, then I can watch it for you.
      </p>
    );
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
        <div className="field">
          <label htmlFor={id + "-dataset"}>Price history</label>
          <select
            id={id + "-dataset"}
            value={chosen}
            onChange={(e) => setDatasetId(e.target.value)}
          >
            {datasets.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name}
              </option>
            ))}
          </select>
        </div>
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
        <div className="field">
          <label htmlFor={id + "-symbols"}>Symbols (optional)</label>
          <input
            id={id + "-symbols"}
            value={symbols}
            onChange={(e) => setSymbols(e.target.value)}
            placeholder={
              kind === "cointegration_zscore" ? "AAPL, MSFT" : "All in history"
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
        <button className="primary" type="submit" disabled={saving || !chosen}>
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

/** Standing statistical checks: the marmot tells you when a number crosses a line. */
export function MonitorsSettings() {
  const { monitors, setMonitors, loadError, load } = useMonitors();
  return (
    <section className="settings-block" aria-labelledby="settings-monitors">
      <div className="settings-label">
        <h2 id="settings-monitors">Statistical monitors</h2>
        <p>I check these on your price history and tell you when one trips.</p>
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
