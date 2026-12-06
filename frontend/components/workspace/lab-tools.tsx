"use client";
import {
  useCallback,
  useEffect,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import { api, record, rows, type Json, type RecordData } from "@/lib/client";
import { label } from "@/lib/format";
import type { ToolId } from "@/lib/research-tools";
import { problemText } from "@/lib/routines";
import { get, num, split } from "./form-data";
import { Field, Panel } from "./shared";
import { useWorkspace } from "./workspace-provider";

/** The research lab: journaled experiments, regimes, forecasts, attribution and anomalies. */
export const labToolIds = [
  "experiment-journal",
  "regime-diagnostics",
  "forecast-compare",
  "portfolio-attribution",
  "anomaly-scan",
] as const satisfies readonly ToolId[];
type LabToolId = (typeof labToolIds)[number];
export const isLabTool = (id: string | null): id is LabToolId =>
  labToolIds.includes(id as LabToolId);

type Obj = Record<string, Json>;

/* ------------------------------- formatting ------------------------------- */

const n = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null;
const fx = (v: unknown, digits = 2) => {
  const x = n(v);
  return x === null
    ? "—"
    : x.toLocaleString("en", {
        minimumFractionDigits: digits,
        maximumFractionDigits: digits,
      });
};
/** A fraction as a percentage. */
const pc = (v: unknown, digits = 2) => {
  const x = n(v);
  return x === null ? "—" : fx(x * 100, digits) + "%";
};
/** A number that is already a percentage. */
const pct = (v: unknown, digits = 1) => {
  const x = n(v);
  return x === null ? "—" : fx(x, digits) + "%";
};
const pv = (v: unknown) => {
  const x = n(v);
  return x === null ? "—" : x < 0.001 ? "<0.001" : x.toFixed(3);
};
const usd = (v: unknown) => {
  const x = n(v);
  if (x === null) return "—";
  const body = Math.abs(x).toLocaleString("en", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return (x < 0 ? "-$" : "$") + body;
};
const day = (v: unknown) => (typeof v === "string" && v ? v.slice(0, 10) : "—");
const txt = (v: unknown) => (typeof v === "string" ? v : "");
const words = (v: unknown) => (typeof v === "string" && v ? label(v) : "—");
const strings = (v: unknown): string[] =>
  Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
const range = (v: unknown) =>
  Array.isArray(v) && v.length === 2 ? `${fx(v[0])} to ${fx(v[1])}` : "—";
const yes = (v: unknown) => (v === true ? "Yes" : v === false ? "No" : "—");
const isoDay = (ms: number) => new Date(ms).toISOString().slice(0, 10);
/** "backtest:<id>" or "paper:<id>"; ids themselves contain colons. */
const parseSource = (value: string): [string, string] => {
  const at = value.indexOf(":");
  return at < 0 ? ["", value] : [value.slice(0, at), value.slice(at + 1)];
};

/* --------------------------------- pieces --------------------------------- */

function Stats({ items }: { items: [string, ReactNode][] }) {
  return (
    <div className="metric-strip quant-metrics">
      {items.map(([k, v]) => (
        <div key={k}>
          <small>{k}</small>
          <strong>{v}</strong>
        </div>
      ))}
    </div>
  );
}

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="quant-group">
      <h3>{title}</h3>
      {children}
    </section>
  );
}

function Takeaways({ tool, items }: { tool: string; items: string[] }) {
  if (!items.length) return null;
  return (
    <section className="takeaways" aria-labelledby={"takeaways-" + tool}>
      <h3 id={"takeaways-" + tool}>What stands out</h3>
      <ul>
        {items.map((t, i) => (
          <li key={i}>{t}</li>
        ))}
      </ul>
    </section>
  );
}

function Lines({ items }: { items: ReactNode[] }) {
  if (!items.length) return null;
  return (
    <ul className="lab-lines">
      {items.map((t, i) => (
        <li key={i}>{t}</li>
      ))}
    </ul>
  );
}

function Pill({
  status,
  children,
}: {
  status: "connected" | "untested" | "error";
  children: ReactNode;
}) {
  return (
    <span className="status-pill" data-status={status}>
      <i aria-hidden="true" />
      {children}
    </span>
  );
}

type Column = { title: string; cell: (row: Obj) => ReactNode };
function Grid({
  caption,
  columns,
  data,
  wrap = false,
  empty = "Nothing to show.",
}: {
  caption: string;
  columns: Column[];
  data: Obj[];
  wrap?: boolean;
  empty?: string;
}) {
  if (!data.length) return <p className="quiet-note">{empty}</p>;
  return (
    <div className={"table-scroll" + (wrap ? " lab-wrap" : "")}>
      <table>
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c.title} scope="col">
                {c.title}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {data.map((row, i) => (
            <tr key={i}>
              {columns.map((c) => (
                <td key={c.title}>{c.cell(row)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Notes({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null;
  return (
    <details>
      <summary>{title}</summary>
      <Lines items={items} />
    </details>
  );
}

function ResultShell({
  tool,
  value,
  children,
}: {
  tool: LabToolId;
  value: unknown;
  children: ReactNode;
}) {
  return (
    <section className="panel quant-panel" aria-label="Result">
      <div className="result quant-result lab-result" data-tool={tool}>
        {children}
        <details>
          <summary>Recorded result and provenance</summary>
          <pre>{JSON.stringify(value, null, 2)}</pre>
        </details>
      </div>
    </section>
  );
}

function NeedsHistory() {
  const { selectSection } = useWorkspace();
  return (
    <div className="tool-empty">
      <p>Add a price history to run this.</p>
      <div className="tool-links">
        <button type="button" onClick={() => selectSection("market-import")}>
          Import price history
        </button>
        <button type="button" onClick={() => selectSection("market-fetch")}>
          Fetch price history
        </button>
      </div>
    </div>
  );
}

/** Runs one request outside the shared result slot and keeps its own problem line. */
function useTask() {
  const [working, setWorking] = useState(false);
  const [problem, setProblem] = useState("");
  async function run<T>(action: () => Promise<T>, done: (value: T) => void) {
    setWorking(true);
    setProblem("");
    try {
      done(await action());
    } catch (e) {
      setProblem(
        e instanceof Error ? problemText(e.message) : "That did not work.",
      );
    } finally {
      setWorking(false);
    }
  }
  return { working, problem, run };
}

/** The price history a form starts on: the selected one, else the first. */
function useChosenDataset() {
  const { datasets, selectedDataset } = useWorkspace();
  const [picked, setPicked] = useState("");
  const chosen =
    datasets.find((d) => d.id === picked) ??
    datasets.find((d) => d.id === selectedDataset) ??
    datasets[0];
  return { chosen, setPicked };
}

function DatasetPick({
  title = "Price history",
  value,
  onChange,
}: {
  title?: string;
  value: string | undefined;
  onChange: (id: string) => void;
}) {
  const { datasets } = useWorkspace();
  return (
    <label className="field">
      <span>{title}</span>
      <select
        name="dataset_id"
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value)}
        required
      >
        {datasets.map((d) => (
          <option key={d.id} value={d.id}>
            {d.name}
          </option>
        ))}
      </select>
    </label>
  );
}

const verdictStatus = (verdict: unknown) =>
  verdict === "promising"
    ? "connected"
    : verdict === "rejected"
      ? "error"
      : "untested";

/* ---------------------------- experiment journal --------------------------- */

function AuditView({ audit }: { audit: Obj }) {
  const status = txt(audit.status);
  const issues = rows(audit.issues);
  return (
    <div className="lab-result" aria-label="Point-in-time audit result">
      <p>
        <Pill
          status={
            status === "ok"
              ? "connected"
              : status === "leakage_detected"
                ? "error"
                : "untested"
          }
        >
          {words(status)}
        </Pill>
      </p>
      <Stats
        items={[
          ["Source", txt(audit.source) || "—"],
          ["Sessions", fx(audit.sessions, 0)],
          ["Bars", fx(audit.bars_count, 0)],
          ["First bar", day(audit.first_bar)],
          ["Last bar", day(audit.last_bar)],
          ["News checked", fx(audit.news_checked, 0)],
        ]}
      />
      <p className="lab-note">{txt(audit.survivorship_disclosure)}</p>
      {strings(audit.warnings).length > 0 && (
        <Group title="Warnings">
          <Lines items={strings(audit.warnings)} />
        </Group>
      )}
      {issues.length > 0 && (
        <Group title="Issues">
          <Lines
            items={issues.map((i) => (
              <>
                <strong>{words(i.code)}</strong> ({words(i.severity)}):{" "}
                {txt(i.detail)}
              </>
            ))}
          />
        </Group>
      )}
      {!issues.length && !strings(audit.warnings).length && (
        <p className="quiet-note">No warnings or issues found.</p>
      )}
      <Notes title="Assumptions" items={strings(audit.assumptions)} />
      <Notes title="Limitations" items={strings(audit.limitations)} />
    </div>
  );
}

function holdoutState(h: RecordData) {
  return h.snooped === true ? "snooped" : txt(h.status) || "sealed";
}

function ExperimentResult({ value }: { value: Obj }) {
  const evaluation = record(value.evaluation);
  const target = record(evaluation.target);
  const over = record(evaluation.overfitting);
  const criteria = record(value.verdict_criteria);
  const sweep = record(value.cost_sensitivity);
  return (
    <ResultShell tool="experiment-journal" value={value}>
      <p className="quant-lead">
        <strong>{txt(value.name)}</strong>{" "}
        <Pill status={verdictStatus(value.verdict)}>
          {words(value.verdict)}
        </Pill>
      </p>
      <p className="lab-note">{txt(value.summary)}</p>
      <Stats
        items={[
          ["Net Sharpe", fx(target.sharpe)],
          ["95% interval", range(target.sharpe_ci_95)],
          ["Deflated Sharpe", fx(record(over.deflated_sharpe).dsr)],
          ["Trials counted", fx(over.trial_count_used, 0)],
          ["Total return", pc(target.total_return, 1)],
          ["Max drawdown", pc(target.max_drawdown, 1)],
          ["t-statistic", fx(criteria.t_stat)],
          ["Audit", words(record(value.pit_audit).status)],
        ]}
      />
      <Group title="Why this verdict">
        <Lines items={strings(value.verdict_reasons)} />
      </Group>
      {strings(value.warnings).length > 0 && (
        <Group title="Warnings">
          <Lines items={strings(value.warnings)} />
        </Group>
      )}
      <Group title="Cost sensitivity">
        <Grid
          caption="Return and Sharpe at several one-way cost levels"
          data={rows(sweep.rows)}
          columns={[
            {
              title: "One-way cost (bps)",
              cell: (r) => fx(r.one_way_cost_bps, 1),
            },
            { title: "Total return", cell: (r) => pc(r.total_return, 1) },
            { title: "Sharpe", cell: (r) => fx(r.sharpe) },
            { title: "Max drawdown", cell: (r) => pc(r.max_drawdown, 1) },
          ]}
        />
      </Group>
      <Notes title="Assumptions" items={strings(value.assumptions)} />
    </ResultShell>
  );
}

function ComparisonView({ data }: { data: Obj }) {
  return (
    <div className="lab-result" aria-label="Experiment comparison">
      <p className="lab-note">{txt(data.summary)}</p>
      {data.comparable === false && (
        <p className="notice">
          These runs used different data slices or periods, so their Sharpe
          ratios are not directly comparable.
        </p>
      )}
      <Grid
        caption="Experiments side by side"
        data={rows(data.experiments)}
        columns={[
          { title: "Rank", cell: (r) => fx(r.rank, 0) },
          { title: "Experiment", cell: (r) => txt(r.name) },
          { title: "Strategy", cell: (r) => txt(r.strategy_name) || "—" },
          { title: "Split", cell: (r) => words(r.split_mode) },
          { title: "Net Sharpe", cell: (r) => fx(r.net_sharpe) },
          { title: "95% interval", cell: (r) => range(r.sharpe_ci_95) },
          { title: "Deflated Sharpe", cell: (r) => fx(r.dsr) },
          { title: "Trials", cell: (r) => fx(r.trials, 0) },
          { title: "Overfit probability", cell: (r) => pc(r.pbo, 0) },
          { title: "Verdict", cell: (r) => words(r.verdict) },
          {
            title: "Flags",
            cell: (r) => strings(r.flags).map(label).join(", ") || "—",
          },
        ]}
      />
    </div>
  );
}

function ExperimentJournal() {
  const { datasets, strategies, busy, form, result, selectSection } =
    useWorkspace();
  const [holdouts, setHoldouts] = useState<RecordData[]>([]);
  const [experiments, setExperiments] = useState<RecordData[]>([]);
  const [loadProblem, setLoadProblem] = useState("");
  const reload = useCallback(async () => {
    try {
      const [h, e] = await Promise.all([
        api<RecordData[]>("research/holdouts"),
        api<RecordData[]>("research/experiments"),
      ]);
      setHoldouts(rows(h));
      setExperiments(rows(e));
      setLoadProblem("");
    } catch (e) {
      setLoadProblem(
        e instanceof Error ? problemText(e.message) : "Could not load.",
      );
    }
  }, []);
  // A finished experiment job changes the journal and the holdouts.
  useEffect(() => {
    void reload();
  }, [reload, result]);

  const audit = useTask();
  const [audited, setAudited] = useState<Obj | null>(null);
  const auditPick = useChosenDataset();

  const seal = useTask();
  const [sealed, setSealed] = useState("");
  const sealPick = useChosenDataset();
  const sealStart = sealPick.chosen
    ? (() => {
        const from = Date.parse(sealPick.chosen.start);
        const to = Date.parse(sealPick.chosen.end);
        return Number.isFinite(from) && Number.isFinite(to) && to > from
          ? isoDay(from + (to - from) * 0.75)
          : "";
      })()
    : "";

  const runPick = useChosenDataset();
  const [pickedHoldout, setPickedHoldout] = useState<string | null>(null);
  const [pickedMode, setPickedMode] = useState<string | null>(null);
  const holdoutId = pickedHoldout ?? holdouts.at(-1)?.id ?? "";
  const splitMode = pickedMode ?? (holdoutId ? "dev" : "full");

  const [selected, setSelected] = useState<string[]>([]);
  const compare = useTask();
  const [comparison, setComparison] = useState<Obj | null>(null);

  const finished = result !== null && !record(result).operation;
  const experiment = finished ? record(result) : null;
  const shown = experiment && typeof experiment.verdict === "string";

  if (!datasets.length)
    return (
      <section className="panel quant-panel">
        <NeedsHistory />
      </section>
    );

  function onAudit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    void audit.run(
      () =>
        api<Obj>("research/pit-audit", { dataset_id: get(data, "dataset_id") }),
      setAudited,
    );
  }
  function onSeal(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setSealed("");
    void seal.run(
      () =>
        api<RecordData>("research/holdouts", {
          name: get(data, "name").trim(),
          dataset_id: get(data, "dataset_id"),
          holdout_start: get(data, "holdout_start") + "T00:00:00Z",
          purge_bars: num(data, "purge_bars"),
          embargo_bars: num(data, "embargo_bars"),
        }),
      (saved) => {
        setSealed("Sealed “" + txt(saved.name) + "”.");
        setPickedHoldout(null);
        void reload();
      },
    );
  }
  function onCompare() {
    void compare.run(
      () =>
        api<Obj>("research/experiments/compare", { experiment_ids: selected }),
      setComparison,
    );
  }
  const toggle = (id: string, on: boolean) =>
    setSelected((list) =>
      on ? [...list.filter((x) => x !== id), id] : list.filter((x) => x !== id),
    );

  return (
    <>
      <Panel
        title="Point-in-time audit"
        subtitle="Look-ahead leakage, survivorship and data gaps in a price history."
      >
        <form
          className="form-grid"
          aria-label="Point-in-time audit"
          onSubmit={onAudit}
        >
          <DatasetPick
            value={auditPick.chosen?.id}
            onChange={auditPick.setPicked}
          />
          <button className="primary" disabled={busy || audit.working}>
            {audit.working ? "Auditing…" : "Run PIT audit"}
          </button>
        </form>
        <p className="form-problem" role="alert">
          {audit.problem}
        </p>
        {audited && <AuditView audit={audited} />}
      </Panel>

      <Panel
        title="Frozen holdouts"
        subtitle="Seal the tail of a history. Development runs never see it."
      >
        <form
          className="form-grid"
          aria-label="Seal a frozen holdout"
          onSubmit={onSeal}
        >
          <Field name="name" title="Holdout name" value="Final quarter" />
          <DatasetPick
            value={sealPick.chosen?.id}
            onChange={sealPick.setPicked}
          />
          <label className="field">
            <span>Holdout starts</span>
            <input
              key={sealPick.chosen?.id}
              name="holdout_start"
              type="date"
              defaultValue={sealStart}
              required
            />
          </label>
          <Field
            name="purge_bars"
            title="Purge (sessions)"
            type="number"
            min={0}
            max={60}
            step={1}
            value={5}
          />
          <Field
            name="embargo_bars"
            title="Embargo (sessions)"
            type="number"
            min={0}
            max={60}
            step={1}
            value={5}
          />
          <button className="primary" disabled={busy || seal.working}>
            {seal.working ? "Sealing…" : "Seal frozen holdout"}
          </button>
        </form>
        <p className="form-problem" role="alert">
          {seal.problem}
        </p>
        <p className="form-saved" role="status">
          {sealed}
        </p>
        {holdouts.length > 0 ? (
          <ul className="lab-list" aria-label="Saved holdouts">
            {[...holdouts].reverse().map((h) => {
              const state = holdoutState(h);
              return (
                <li className="lab-item" key={h.id}>
                  <div className="lab-item-head">
                    <strong>{txt(h.name)}</strong>
                    <Pill
                      status={
                        state === "sealed"
                          ? "connected"
                          : state === "snooped"
                            ? "error"
                            : "untested"
                      }
                    >
                      {label(state)}
                    </Pill>
                  </div>
                  <p className="lab-meta">
                    Development cutoff {day(h.dev_cutoff)} · Holdout starts{" "}
                    {day(h.holdout_start)} · {fx(h.dev_sessions, 0)} development
                    and {fx(h.holdout_sessions, 0)} holdout sessions
                  </p>
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="quiet-note">No frozen holdouts yet.</p>
        )}
      </Panel>

      <Panel
        title="Run a journaled experiment"
        subtitle="Paper only. Every run is recorded and counted in later deflated Sharpe ratios."
      >
        {!strategies.length ? (
          <div className="tool-empty">
            <p>Create a strategy to run an experiment.</p>
            <div className="tool-links">
              <button
                type="button"
                onClick={() => selectSection("strategy-create")}
              >
                Create a strategy
              </button>
            </div>
          </div>
        ) : (
          <form
            className="form-grid"
            aria-label="Run a journaled experiment"
            onSubmit={form((d) => {
              const mode = splitMode;
              return api("research/experiments", {
                name: get(d, "name").trim(),
                hypothesis: get(d, "hypothesis").trim(),
                dataset_id: get(d, "dataset_id"),
                strategy_id: get(d, "strategy_id"),
                holdout_id: holdoutId || undefined,
                split_mode: mode,
                confirm_unseal:
                  mode === "holdout" && d.get("confirm_unseal") === "on",
                capital: num(d, "capital"),
                slippage_bps: num(d, "slippage_bps"),
                spread_bps: num(d, "spread_bps"),
              });
            })}
          >
            <Field
              name="name"
              title="Experiment name"
              value="Baseline momentum"
            />
            <label className="field lab-wide">
              <span>Hypothesis</span>
              <input
                name="hypothesis"
                defaultValue="This strategy earns a positive net Sharpe after costs."
                minLength={5}
                maxLength={600}
                required
                autoComplete="off"
              />
            </label>
            <DatasetPick
              value={runPick.chosen?.id}
              onChange={runPick.setPicked}
            />
            <Field
              name="strategy_id"
              title="Strategy"
              options={strategies.map((s) => ({ value: s.id, label: s.name }))}
            />
            <label className="field">
              <span>Frozen holdout (optional)</span>
              <select
                name="holdout_id"
                value={holdoutId}
                onChange={(e) => setPickedHoldout(e.target.value)}
              >
                <option value="">No holdout</option>
                {[...holdouts].reverse().map((h) => (
                  <option key={h.id} value={h.id}>
                    {txt(h.name)} ({label(holdoutState(h))})
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>Split</span>
              <select
                name="split_mode"
                value={splitMode}
                onChange={(e) => setPickedMode(e.target.value)}
              >
                <option value="dev">Development (before the cutoff)</option>
                <option value="holdout">Holdout (one look)</option>
                <option value="full">Full sample</option>
              </select>
            </label>
            <Field
              name="capital"
              title="Starting capital"
              type="number"
              min={1}
              step="any"
              value={100000}
            />
            <Field
              name="slippage_bps"
              title="Slippage (bps)"
              type="number"
              min={0}
              max={1000}
              step={0.1}
              value={5}
            />
            <Field
              name="spread_bps"
              title="Bid/ask spread (bps)"
              type="number"
              min={0}
              max={1000}
              step={0.1}
              value={2}
            />
            {splitMode === "holdout" && (
              <label className="bot-check">
                <input type="checkbox" name="confirm_unseal" />
                <span>Confirm: unseal the holdout for this one look</span>
              </label>
            )}
            <button className="primary" disabled={busy}>
              Run experiment
            </button>
          </form>
        )}
      </Panel>
      {shown && <ExperimentResult value={experiment!} />}

      <Panel
        title="Saved experiments"
        subtitle="Select two or more to compare them side by side."
      >
        {loadProblem && (
          <p className="form-problem" role="alert">
            {loadProblem}
          </p>
        )}
        {experiments.length > 0 ? (
          <ul className="lab-list" aria-label="Saved experiments">
            {[...experiments].reverse().map((e) => {
              const target = record(record(e.evaluation).target);
              return (
                <li className="lab-item" key={e.id}>
                  <div className="lab-item-head">
                    <label className="bot-check">
                      <input
                        type="checkbox"
                        checked={selected.includes(e.id)}
                        onChange={(ev) => toggle(e.id, ev.target.checked)}
                      />
                      <span>{txt(e.name)}</span>
                    </label>
                    <Pill status={verdictStatus(e.verdict)}>
                      {words(e.verdict)}
                    </Pill>
                  </div>
                  <p className="lab-meta">
                    {words(e.split_mode)} · Net Sharpe {fx(target.sharpe)} ·{" "}
                    {day(e.created_at)}
                    {e.snooped === true ? " · Snooped" : ""}
                  </p>
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="quiet-note">No experiments yet.</p>
        )}
        <div className="lab-actions">
          <button
            type="button"
            className="primary"
            disabled={
              selected.length < 2 || selected.length > 10 || compare.working
            }
            onClick={onCompare}
          >
            {compare.working ? "Comparing…" : "Compare selected"}
          </button>
          <span className="muted">{selected.length} selected</span>
        </div>
        <p className="form-problem" role="alert">
          {compare.problem}
        </p>
        {comparison && <ComparisonView data={comparison} />}
      </Panel>
    </>
  );
}

/* ------------------------- regime diagnostics ------------------------------ */

const bucketColumns: Column[] = [
  { title: "Regime", cell: (r) => txt(r.regime) },
  { title: "Days", cell: (r) => fx(r.observations, 0) },
  { title: "Share", cell: (r) => pct(r.share_pct) },
  { title: "Annualized return", cell: (r) => pc(r.annualized_return, 1) },
  { title: "Annualized volatility", cell: (r) => pc(r.annualized_vol, 1) },
  { title: "Sharpe", cell: (r) => fx(r.sharpe) },
  { title: "Hit rate", cell: (r) => pc(r.hit_rate, 0) },
  { title: "Worst day", cell: (r) => pc(r.worst_bar, 1) },
];
const buckets = (value: unknown): Obj[] =>
  Object.entries(record(value)).map(([name, stats]) => ({
    ...record(stats),
    regime: label(name),
  }));
const shares = (layer: Obj): Obj[] =>
  Object.keys(record(layer.counts)).map((name) => ({
    regime: label(name),
    days: record(layer.counts)[name] ?? null,
    share: record(layer.shares_pct)[name] ?? null,
    spell: record(layer.expected_duration_bars)[name] ?? null,
    average: record(layer.average_duration_bars)[name] ?? null,
  }));
const shareColumns: Column[] = [
  { title: "Regime", cell: (r) => txt(r.regime) },
  { title: "Days", cell: (r) => fx(r.days, 0) },
  { title: "Share", cell: (r) => pct(r.share) },
  { title: "Expected spell (days)", cell: (r) => fx(r.spell, 1) },
  { title: "Average spell (days)", cell: (r) => fx(r.average, 1) },
];

function RegimeResult({ value }: { value: Obj }) {
  const vol = record(value.causal_vol_regime);
  const trend = record(value.trend_drawdown_regime);
  const markov = record(value.markov_switching);
  const breaks = record(value.correlation_and_breaks);
  const corr = record(breaks.rolling_correlation);
  const cusum = record(breaks.cusum);
  const performance = record(value.regime_performance);
  const portfolio = record(performance.portfolio);
  const strategy = record(performance.strategy);
  const states = record(markov.states);
  const estimated = markov.status === "estimated" || "states" in markov;
  return (
    <ResultShell tool="regime-diagnostics" value={value}>
      <Takeaways
        tool="regime-diagnostics"
        items={strings(value.statistical_takeaways)}
      />
      <Stats
        items={[
          ["Symbols", strings(value.symbols).join(", ") || "—"],
          ["Daily returns", fx(value.observations, 0)],
          ["Volatility window", fx(value.window, 0)],
          ["Trend window", fx(value.trend_window, 0)],
        ]}
      />
      <Group title="Causal volatility regime">
        <Stats
          items={[
            ["Now", words(vol.current_regime)],
            ["Annualized volatility", pc(vol.current_vol, 1)],
            ["Percentile", fx(vol.current_percentile, 0)],
            ["EWMA volatility", pc(vol.current_ewma_vol, 1)],
          ]}
        />
        <Grid
          caption="Volatility regimes: time spent and spell lengths"
          columns={shareColumns}
          data={shares(vol)}
        />
      </Group>
      <Group title="Trend and drawdown regime">
        <Stats
          items={[
            ["Now", words(trend.current_regime)],
            ["Drawdown from peak", pc(trend.current_drawdown, 1)],
            ["Vs trend average", pc(trend.current_sma_ratio, 1)],
          ]}
        />
        <Grid
          caption="Trend regimes: time spent and spell lengths"
          columns={shareColumns}
          data={shares(trend)}
        />
      </Group>
      <Group title="Markov-switching states (retrospective, full-sample fit)">
        {estimated ? (
          <>
            <p className="lab-note">
              {txt(markov.scope_warning) ||
                "Retrospective: fitted on the whole sample, not a real-time signal."}
            </p>
            <Stats
              items={[
                [
                  "Turbulent-state probability today",
                  fx(markov.current_smoothed_prob_high_vol),
                ],
                ["Converged", yes(markov.converged)],
                ["EM iterations", fx(markov.iterations, 0)],
                ["Log-likelihood", fx(markov.log_likelihood, 1)],
              ]}
            />
            <Grid
              caption="Two Markov-switching states"
              columns={[
                { title: "State", cell: (r) => txt(r.state) },
                { title: "Annualized mean", cell: (r) => pc(r.mean_ann, 1) },
                {
                  title: "Annualized volatility",
                  cell: (r) => pc(r.vol_ann, 1),
                },
                {
                  title: "Expected spell (days)",
                  cell: (r) => fx(r.expected_duration_bars, 1),
                },
                {
                  title: "Long-run share",
                  cell: (r) => pc(r.stationary_prob, 0),
                },
                {
                  title: "Smoothed share",
                  cell: (r) => pc(r.smoothed_share, 0),
                },
              ]}
              data={[
                { ...record(states.low_vol), state: "Calm (low volatility)" },
                {
                  ...record(states.high_vol),
                  state: "Turbulent (high volatility)",
                },
              ]}
            />
          </>
        ) : (
          <p className="quiet-note">
            {txt(markov.reason) || "The model was not fitted."}
          </p>
        )}
      </Group>
      <Group title="Correlation and structural breaks (causal)">
        {corr.status === "computed" ? (
          <Stats
            items={[
              ["Average correlation", fx(corr.current_avg_correlation)],
              ["Earlier median", fx(corr.expanding_median_correlation)],
              ["Stress spike", yes(corr.stress_correlation_spike)],
            ]}
          />
        ) : (
          <p className="quiet-note">{txt(corr.reason) || "Not computed."}</p>
        )}
        <Grid
          caption="Volatility shifts flagged by the CUSUM test"
          empty="The CUSUM test flagged no volatility shift."
          columns={[
            { title: "Date", cell: (r) => day(r.timestamp) },
            {
              title: "Direction",
              cell: (r) => (r.direction === "up" ? "Upward" : "Downward"),
            },
            { title: "CUSUM statistic", cell: (r) => fx(r.cusum_stat) },
          ]}
          data={rows(cusum.breaks)}
        />
      </Group>
      <Group title="Performance by regime (regime at the prior close)">
        <Grid
          caption="Portfolio returns by volatility regime"
          columns={bucketColumns}
          data={buckets(portfolio.by_vol_regime)}
        />
        <Grid
          caption="Portfolio returns by trend regime"
          columns={bucketColumns}
          data={buckets(portfolio.by_trend_regime)}
        />
        {Object.keys(strategy).length > 0 && (
          <>
            <p className="quant-lead">
              <strong>
                {txt(record(strategy.source).name) || "Strategy"} (
                {words(record(strategy.source).kind)})
              </strong>
            </p>
            <Grid
              caption="Strategy returns by volatility regime"
              columns={bucketColumns}
              data={buckets(strategy.by_vol_regime)}
            />
            <Grid
              caption="Strategy returns by trend regime"
              columns={bucketColumns}
              data={buckets(strategy.by_trend_regime)}
            />
          </>
        )}
      </Group>
      <Notes title="Assumptions" items={strings(value.assumptions)} />
      <Notes title="Limitations" items={strings(value.limitations)} />
    </ResultShell>
  );
}

function RegimeDiagnostics() {
  const { datasets, backtests, papers, busy, form, result } = useWorkspace();
  const { chosen, setPicked } = useChosenDataset();
  if (!datasets.length)
    return (
      <section className="panel quant-panel">
        <NeedsHistory />
      </section>
    );
  const done = result !== null && !record(result).operation;
  return (
    <>
      <section className="panel quant-panel">
        <form
          className="form-grid"
          aria-label="Regime diagnostics"
          onSubmit={form((d) => {
            const symbols = split(get(d, "symbols"));
            const [kind, id] = parseSource(get(d, "source"));
            return api("quant/regime-diagnostics", {
              dataset_id: get(d, "dataset_id"),
              symbols: symbols.length ? symbols : undefined,
              window: num(d, "window"),
              trend_window: num(d, "trend_window"),
              backtest_id: kind === "backtest" ? id : undefined,
              paper_id: kind === "paper" ? id : undefined,
            });
          })}
        >
          <DatasetPick value={chosen?.id} onChange={setPicked} />
          <Field
            name="symbols"
            title="Symbols (optional, comma separated)"
            required={false}
          />
          <Field
            name="window"
            title="Volatility window (days)"
            type="number"
            min={5}
            max={252}
            step={1}
            value={20}
          />
          <Field
            name="trend_window"
            title="Trend window (days)"
            type="number"
            min={10}
            max={252}
            step={1}
            value={60}
          />
          <label className="field">
            <span>Condition a strategy (optional)</span>
            <select name="source" defaultValue="">
              <option value="">None</option>
              {backtests.length > 0 && (
                <optgroup label="Saved backtests">
                  {[...backtests].reverse().map((b) => (
                    <option key={b.id} value={"backtest:" + b.id}>
                      {txt(b.name) || b.id}
                    </option>
                  ))}
                </optgroup>
              )}
              {papers.length > 0 && (
                <optgroup label="Paper accounts">
                  {[...papers].reverse().map((p) => (
                    <option key={p.id} value={"paper:" + p.id}>
                      {txt(p.name) || p.id}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </label>
          <button className="primary" disabled={busy}>
            Diagnose regimes
          </button>
        </form>
        <p className="muted">
          Descriptive research only. Nothing here changes a strategy.
        </p>
      </section>
      {done && <RegimeResult value={record(result)} />}
    </>
  );
}

/* --------------------------- forecast comparison --------------------------- */

function ForecastResult({ value }: { value: Obj }) {
  const prov = record(value.provenance);
  const models = record(value.models);
  const board = record(value.leaderboard);
  const kronos = record(value.kronos);
  const qwen = record(value.qwen_directional);
  const scores = record(qwen.scores);
  const nominal = n(prov.nominal_coverage) ?? 0.9;
  const metricsOf = (model: string): Obj =>
    model === "kronos" ? record(kronos.metrics) : record(models[model]);
  const board_rows = rows(board.by_crps).map((r) => {
    const m = metricsOf(txt(r.model));
    return {
      ...r,
      mae: m.mae ?? null,
      rmse: m.rmse ?? null,
      ratio: record(m.calibration).calibration_ratio ?? null,
    } as Obj;
  });
  return (
    <ResultShell tool="forecast-compare" value={value}>
      <Takeaways
        tool="forecast-compare"
        items={strings(value.statistical_takeaways)}
      />
      <Stats
        items={[
          ["Symbol", txt(prov.symbol) || "—"],
          ["Horizon (bars)", fx(prov.horizon, 0)],
          ["Origins scored", fx(prov.origins_evaluated, 0)],
          ["First origin", day(prov.first_origin)],
          ["Last origin", day(prov.last_origin)],
          ["Synthetic data", yes(prov.fixture)],
        ]}
      />
      <Group title="Leaderboard by CRPS">
        <Grid
          caption="Models ranked by continuous ranked probability score"
          columns={[
            { title: "Rank", cell: (r) => fx(r.rank, 0) },
            { title: "Model", cell: (r) => words(r.model) },
            { title: "CRPS", cell: (r) => fx(r.crps, 5) },
            { title: "MAE", cell: (r) => fx(r.mae, 5) },
            { title: "RMSE", cell: (r) => fx(r.rmse, 5) },
            { title: "MASE", cell: (r) => fx(r.mase, 3) },
            {
              title: `${Math.round(nominal * 100)}% coverage`,
              cell: (r) => pc(r.empirical_coverage, 0),
            },
            { title: "Calibration ratio", cell: (r) => fx(r.ratio) },
            { title: "DM p-value vs naive", cell: (r) => pv(r.dm_p_value) },
            {
              title: "Beats naive at 95%",
              cell: (r) =>
                r.model === board.benchmark
                  ? "Baseline"
                  : yes(r.beats_naive_95pct),
            },
          ]}
          data={board_rows}
        />
        <p className="muted">
          DM is the Diebold-Mariano test with the Harvey-Leybourne-Newbold
          correction, against the naive random walk.
        </p>
      </Group>
      {Object.keys(kronos).length > 0 && (
        <Group title="Kronos">
          <Stats
            items={[
              ["Status", words(kronos.status)],
              ["Origins scored", fx(kronos.origins_evaluated, 0)],
            ]}
          />
          {txt(kronos.reason) && (
            <p className="lab-note">{txt(kronos.reason)}</p>
          )}
        </Group>
      )}
      {Object.keys(qwen).length > 0 && (
        <Group title="Qwen direction probabilities">
          <Stats
            items={[
              ["Status", words(qwen.status)],
              ["Valid forecasts", fx(qwen.valid_forecasts, 0)],
              ["Brier score", fx(scores.brier, 3)],
              ["Calibration error (ECE)", fx(scores.ece, 3)],
              ["Hit rate", pc(scores.directional_accuracy, 0)],
              ["Brier skill", fx(scores.brier_skill_score)],
            ]}
          />
          {txt(qwen.reason) && <p className="lab-note">{txt(qwen.reason)}</p>}
        </Group>
      )}
      <Notes title="Assumptions" items={strings(value.assumptions)} />
      <Notes title="Limitations" items={strings(value.limitations)} />
    </ResultShell>
  );
}

function ForecastCompare() {
  const { datasets, busy, form, result } = useWorkspace();
  const { chosen, setPicked } = useChosenDataset();
  if (!datasets.length)
    return (
      <section className="panel quant-panel">
        <NeedsHistory />
      </section>
    );
  const done = result !== null && !record(result).operation;
  return (
    <>
      <section className="panel quant-panel">
        <form
          className="form-grid"
          aria-label="Forecast comparison"
          onSubmit={form((d) =>
            api("research/forecast-compare", {
              dataset_id: get(d, "dataset_id"),
              symbol: get(d, "symbol"),
              horizon: num(d, "horizon"),
              min_train: num(d, "min_train"),
              step: num(d, "step"),
              include_kronos: d.get("include_kronos") === "on",
              include_qwen: d.get("include_qwen") === "on",
            }),
          )}
        >
          <DatasetPick value={chosen?.id} onChange={setPicked} />
          <Field
            key={chosen?.id}
            name="symbol"
            title="Symbol"
            options={chosen?.symbols ?? []}
          />
          <Field
            name="horizon"
            title="Horizon (bars)"
            type="number"
            min={1}
            max={20}
            step={1}
            value={1}
          />
          <Field
            name="min_train"
            title="Minimum training bars"
            type="number"
            min={20}
            max={500}
            step={1}
            value={60}
          />
          <Field
            name="step"
            title="Step between origins"
            type="number"
            min={1}
            max={20}
            step={1}
            value={1}
          />
          <label className="bot-check">
            <input type="checkbox" name="include_kronos" />
            <span>Include Kronos</span>
          </label>
          <label className="bot-check">
            <input type="checkbox" name="include_qwen" />
            <span>Include Qwen direction probabilities</span>
          </label>
          <button className="primary" disabled={busy}>
            Compare forecasts
          </button>
        </form>
        <p className="muted">
          Scores come from Python on recorded data. Qwen only states a direction
          probability.
        </p>
      </section>
      {done && <ForecastResult value={record(result)} />}
    </>
  );
}

/* ----------------------------- attribution --------------------------------- */

function AttributionResult({ value }: { value: Obj }) {
  const prov = record(value.provenance);
  const pnl = record(value.pnl_decomposition);
  const bf = record(value.brinson_fachler);
  const capm = record(value.benchmark_regression);
  const multi = record(value.factor_attribution);
  const period = record(prov.period);
  return (
    <ResultShell tool="portfolio-attribution" value={value}>
      <Takeaways
        tool="portfolio-attribution"
        items={strings(value.statistical_takeaways)}
      />
      <p className="quant-lead">
        <strong>{txt(prov.source_name) || "Saved record"}</strong> ·{" "}
        {words(prov.source_kind)} · {day(period.start)} to {day(period.end)} ·{" "}
        {fx(prov.observations, 0)} bars
      </p>
      <Group title="P&L and cost drag">
        <p className="lab-equation">
          Gross P&L {usd(pnl.total_gross_pnl)} − Costs {usd(pnl.total_costs)} ={" "}
          Net P&L {usd(pnl.total_net_pnl)}
        </p>
        <p>
          <Pill status={pnl.reconciled === true ? "connected" : "error"}>
            {pnl.reconciled === true ? "Reconciled" : "Does not reconcile"}
          </Pill>{" "}
          <span className="muted">
            Reconciliation error {usd(pnl.reconciliation_error)}
          </span>
        </p>
        <Stats
          items={[
            ["Realized", usd(pnl.gross_realized_pnl)],
            ["Unrealized", usd(pnl.gross_unrealized_pnl)],
            ["Dividends", usd(pnl.dividends)],
            ["Cash interest", usd(pnl.cash_interest)],
            ["Commission", usd(pnl.total_commission)],
            ["Slippage", usd(pnl.total_slippage)],
            ["Cost drag", fx(pnl.cost_drag_bps, 1) + " bps"],
            ["Net return", pc(pnl.net_return)],
          ]}
        />
        <Grid
          caption="Net P&L by symbol"
          columns={[
            { title: "Symbol", cell: (r) => txt(r.symbol) },
            { title: "Realized", cell: (r) => usd(r.gross_realized_pnl) },
            { title: "Unrealized", cell: (r) => usd(r.gross_unrealized_pnl) },
            { title: "Dividends", cell: (r) => usd(r.dividends) },
            { title: "Commission", cell: (r) => usd(r.commission) },
            { title: "Slippage", cell: (r) => usd(r.slippage) },
            { title: "Net P&L", cell: (r) => usd(r.net_pnl) },
            { title: "Share of capital", cell: (r) => pc(r.contribution_pct) },
          ]}
          data={rows(pnl.by_symbol)}
        />
      </Group>
      <Group title="Brinson-Fachler active attribution">
        {bf.status === "computed" ? (
          <>
            <Stats
              items={[
                ["Allocation", pc(bf.allocation_effect)],
                ["Selection", pc(bf.selection_effect)],
                ["Interaction", pc(bf.interaction_effect)],
                ["Active return", pc(bf.total_active_return)],
                [
                  "Trading and timing residual",
                  pc(bf.trading_and_timing_residual),
                ],
              ]}
            />
            <Grid
              caption="Brinson-Fachler effects by bucket"
              columns={[
                { title: "Bucket", cell: (r) => txt(r.bucket) },
                {
                  title: "Average weight",
                  cell: (r) => pc(r.portfolio_weight, 1),
                },
                {
                  title: "Benchmark weight",
                  cell: (r) => pc(r.benchmark_weight, 1),
                },
                { title: "Allocation", cell: (r) => pc(r.allocation) },
                { title: "Selection", cell: (r) => pc(r.selection) },
                { title: "Interaction", cell: (r) => pc(r.interaction) },
                { title: "Total effect", cell: (r) => pc(r.total_effect) },
              ]}
              data={rows(bf.by_bucket)}
            />
            <p className="muted">
              Benchmark: {words(bf.benchmark_kind)} policy weights.{" "}
              {txt(bf.interpretation)}
            </p>
          </>
        ) : (
          <p className="quiet-note">{txt(bf.reason) || "Not computed."}</p>
        )}
      </Group>
      <Group title="Benchmark regression (Newey-West HAC)">
        {capm.status === "estimated" ? (
          <Stats
            items={[
              ["Benchmark", txt(capm.benchmark)],
              ["Alpha (annualized)", pc(capm.alpha_annualized)],
              ["Alpha p-value", pv(capm.alpha_pvalue)],
              ["Beta", fx(capm.beta)],
              ["Beta HAC SE", fx(capm.beta_se, 3)],
              ["R²", fx(capm.r_squared)],
              ["Tracking error", pc(capm.tracking_error_annualized)],
              ["Information ratio", fx(capm.information_ratio)],
              ["Days", fx(capm.observations, 0)],
            ]}
          />
        ) : (
          <p className="quiet-note">{txt(capm.reason) || "Not estimated."}</p>
        )}
      </Group>
      <Group title="Multi-factor proxy attribution">
        {txt(multi.proxy_disclosure) && (
          <p className="lab-note">{txt(multi.proxy_disclosure)}</p>
        )}
        {multi.status === "estimated" ? (
          <>
            <Stats
              items={[
                ["Alpha (annualized)", pc(multi.alpha_annualized)],
                ["Alpha p-value", pv(multi.alpha_pvalue)],
                ["R²", fx(multi.r_squared)],
                [
                  "Idiosyncratic volatility",
                  pc(multi.idiosyncratic_vol_annualized, 1),
                ],
              ]}
            />
            <Grid
              caption="Proxy factor loadings with HAC standard errors"
              columns={[
                { title: "Factor", cell: (r) => words(r.factor) },
                { title: "Beta", cell: (r) => fx(r.beta) },
                { title: "HAC SE", cell: (r) => fx(r.se, 3) },
                { title: "t-statistic", cell: (r) => fx(r.tstat) },
                { title: "p-value", cell: (r) => pv(r.pvalue) },
                { title: "95% interval", cell: (r) => range(r.ci_95) },
                {
                  title: "Return contribution",
                  cell: (r) => pc(r.return_contribution_annualized),
                },
              ]}
              data={rows(multi.factors)}
            />
          </>
        ) : (
          <p className="quiet-note">{txt(multi.reason) || "Not estimated."}</p>
        )}
        <Lines
          items={rows(multi.excluded_factors).map((f) => (
            <>
              <strong>{words(f.factor)}</strong> was left out: {txt(f.reason)}
            </>
          ))}
        />
      </Group>
      <Notes title="Assumptions" items={strings(value.assumptions)} />
      <Notes title="Limitations" items={strings(value.limitations)} />
    </ResultShell>
  );
}

function PortfolioAttribution() {
  const { backtests, papers, busy, form, result, selectSection } =
    useWorkspace();
  if (!backtests.length && !papers.length)
    return (
      <section className="panel quant-panel">
        <div className="tool-empty">
          <p>Run a backtest or start a paper account to attribute it.</p>
          <div className="tool-links">
            <button type="button" onClick={() => selectSection("backtest")}>
              Run a backtest
            </button>
          </div>
        </div>
      </section>
    );
  const done = result !== null && !record(result).operation;
  return (
    <>
      <section className="panel quant-panel">
        <form
          className="form-grid"
          aria-label="P&L and factor attribution"
          onSubmit={form((d) => {
            const [kind, id] = parseSource(get(d, "source"));
            return api("research/attribution", {
              backtest_id: kind === "backtest" ? id : undefined,
              paper_id: kind === "paper" ? id : undefined,
              risk_free_rate: num(d, "risk_free_rate"),
            });
          })}
        >
          <label className="field">
            <span>Saved backtest or paper account</span>
            <select name="source" required>
              {backtests.length > 0 && (
                <optgroup label="Saved backtests">
                  {[...backtests].reverse().map((b) => (
                    <option key={b.id} value={"backtest:" + b.id}>
                      {txt(b.name) || b.id}
                    </option>
                  ))}
                </optgroup>
              )}
              {papers.length > 0 && (
                <optgroup label="Paper accounts">
                  {[...papers].reverse().map((p) => (
                    <option key={p.id} value={"paper:" + p.id}>
                      {txt(p.name) || p.id}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </label>
          <Field
            name="risk_free_rate"
            title="Annual risk-free rate"
            type="number"
            min={0}
            max={0.25}
            step="any"
            value={0.02}
          />
          <button className="primary" disabled={busy}>
            Attribute performance
          </button>
        </form>
        <p className="muted">
          Virtual fills and recorded data only. Factors are proxies built from
          the history’s own symbols.
        </p>
      </section>
      {done && <AttributionResult value={record(result)} />}
    </>
  );
}

/* ------------------------------ anomaly scan ------------------------------- */

function AnomalyResult({ value }: { value: Obj }) {
  const findings = rows(value.findings);
  const columns: Column[] = [
    { title: "Symbol", cell: (r) => txt(r.symbol) },
    { title: "Detector", cell: (r) => words(r.detector) },
    { title: "Robust z", cell: (r) => fx(r.z_score) },
    { title: "Raw p", cell: (r) => pv(r.p_value) },
    { title: "BH q-value", cell: (r) => pv(r.q_value) },
    { title: "What happened", cell: (r) => txt(r.plain_explanation) },
  ];
  return (
    <ResultShell tool="anomaly-scan" value={value}>
      <p className="notice" role="note">
        Read-only — no strategy or risk limits changed
      </p>
      <p className="lab-note">{txt(value.summary)}</p>
      <Stats
        items={[
          ["Tests run", fx(value.tests_run, 0)],
          ["FDR q", fx(value.fdr_q, 2)],
          ["Suppressed by FDR", fx(value.suppressed_by_fdr_count, 0)],
          ["Survived", fx(findings.length, 0)],
          ["Data through", day(value.data_through)],
          ["Lookback (bars)", fx(value.lookback, 0)],
        ]}
      />
      <Group title="Findings that survived FDR control">
        <Grid
          caption="Anomalies that survived Benjamini-Hochberg control"
          empty="Nothing survived the false discovery rate correction."
          wrap
          columns={columns}
          data={findings}
        />
      </Group>
      <Group title="Near misses">
        <Grid
          caption="The most surprising tests that did not survive"
          empty="No near misses."
          wrap
          columns={columns}
          data={rows(value.near_misses)}
        />
      </Group>
      <Takeaways
        tool="anomaly-scan"
        items={strings(value.statistical_takeaways)}
      />
      <Notes title="Assumptions" items={strings(value.assumptions)} />
      <Notes title="Limitations" items={strings(value.limitations)} />
    </ResultShell>
  );
}

function AnomalyScan() {
  const { datasets, busy, form, result } = useWorkspace();
  const { chosen, setPicked } = useChosenDataset();
  if (!datasets.length)
    return (
      <section className="panel quant-panel">
        <NeedsHistory />
      </section>
    );
  const done = result !== null && !record(result).operation;
  return (
    <>
      <section className="panel quant-panel">
        <form
          className="form-grid"
          aria-label="Anomaly scanner"
          onSubmit={form((d) => {
            const symbols = split(get(d, "symbols"));
            return api("research/anomalies", {
              dataset_id: get(d, "dataset_id"),
              symbols: symbols.length ? symbols : undefined,
              fdr_q: num(d, "fdr_q"),
              lookback: num(d, "lookback"),
            });
          })}
        >
          <DatasetPick value={chosen?.id} onChange={setPicked} />
          <Field
            name="symbols"
            title="Symbols (optional, comma separated)"
            required={false}
          />
          <Field
            name="fdr_q"
            title="False discovery rate (q)"
            type="number"
            min={0.001}
            max={0.5}
            step="any"
            value={0.1}
          />
          <Field
            name="lookback"
            title="Lookback (bars)"
            type="number"
            min={20}
            max={252}
            step={1}
            value={60}
          />
          <button className="primary" disabled={busy}>
            Scan for anomalies
          </button>
        </form>
        <p className="muted">
          Read-only research. A scan never changes a strategy or a risk limit.
        </p>
      </section>
      {done && <AnomalyResult value={record(result)} />}
    </>
  );
}

/* --------------------------------- the tools -------------------------------- */

/** Forms and results for the research lab tools. */
export function LabTools() {
  const { section } = useWorkspace();
  if (!isLabTool(section)) return null;
  switch (section) {
    case "experiment-journal":
      return <ExperimentJournal key={section} />;
    case "regime-diagnostics":
      return <RegimeDiagnostics key={section} />;
    case "forecast-compare":
      return <ForecastCompare key={section} />;
    case "portfolio-attribution":
      return <PortfolioAttribution key={section} />;
    case "anomaly-scan":
      return <AnomalyScan key={section} />;
  }
}
