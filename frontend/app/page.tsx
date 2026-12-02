"use client";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import ReactMarkdown from "react-markdown";
import { FieldChat } from "@/components/field-chat";
import type { ToolId } from "@/lib/research-tools";
import {
  CurrentHero,
  CurrentOverview,
  Holdings,
  type CurrentSection,
} from "@/components/current-overview";
import {
  EquityCharts,
  SeriesChart,
  TrainingCharts,
} from "@/components/research-charts";
import {
  api,
  record,
  rows,
  upload,
  type Job,
  type Json,
  type Market,
  type Portfolio,
  type RecordData,
  type Strategy,
} from "@/lib/client";

const workspaceTools: Record<CurrentSection, readonly ToolId[]> = {
  Overview: [],
  Portfolio: ["holdings", "ledger", "portfolio-create", "risk"],
  "Market data": [
    "market-library",
    "market-import",
    "market-fetch",
    "watchlist",
    "watches",
  ],
  Strategies: ["strategies", "strategy-create"],
  Simulator: ["backtest", "experiments"],
  "Paper trading": ["paper", "paper-create"],
  Signals: ["signals", "signal-evaluate", "news", "headline"],
  "Cash flow": ["forecast", "cash-import"],
  "Tax research": ["tax"],
  Models: ["models", "train"],
  Assistant: ["memory", "reports", "demo", "documents", "catch-up"],
};
const workspaceSections = Object.keys(workspaceTools) as CurrentSection[];

const money = (n: number, currency = "USD") =>
  new Intl.NumberFormat("en-CA", {
    style: "currency",
    currency,
    maximumFractionDigits: 0,
  }).format(n);
const number = (value: Json | undefined) =>
  typeof value === "number" ? value : 0;
const text = (value: Json | undefined) =>
  typeof value === "string" ? value : "";
const methods = [
  "equal_weight",
  "mean_variance",
  "min_volatility",
  "risk_parity",
  "black_litterman",
  "cvar",
];
const label = (s: string) =>
  s.replaceAll("_", " ").replace(/^\w/, (c) => c.toUpperCase());
function ThemeSwitch({
  theme,
  onChange,
  disabled = false,
}: {
  theme: "light" | "dark";
  onChange: () => void;
  disabled?: boolean;
}) {
  const next = theme === "light" ? "dark" : "light";
  return (
    <button
      className="theme-toggle"
      type="button"
      onClick={onChange}
      disabled={disabled}
      aria-label={"Switch to " + next + " mode"}
      title={"Switch to " + next + " mode"}
    >
      <svg
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
        aria-hidden
      >
        {next === "dark" ? (
          <path d="M20.6 13.2A8.8 8.8 0 0 1 10.8 3.4a8.8 8.8 0 1 0 9.8 9.8Z" />
        ) : (
          <>
            <circle cx="12" cy="12" r="4" />
            <path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.4 1.4m11.2 11.2L19 19M5 19l1.4-1.4M17.6 6.4 19 5" />
          </>
        )}
      </svg>
      <span className="theme-label">{label(next)} mode</span>
    </button>
  );
}
function Icon({ name }: { name: "Simulator" | "Models" }) {
  const path =
    name === "Simulator"
      ? "M4 3l17 9L4 21z"
      : "M12 3l9 5v8l-9 5-9-5V8z M3 8l9 5 9-5 M12 13v8";
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
    >
      <path d={path} />
    </svg>
  );
}
function Field({
  name,
  title,
  value,
  options,
  type = "text",
  min,
  max,
  step,
  required = true,
}: {
  name: string;
  title: string;
  value?: string | number;
  options?: (string | { value: string; label: string })[];
  type?: string;
  min?: number;
  max?: number;
  step?: number | string;
  required?: boolean;
}) {
  return (
    <label className="field">
      <span>{title}</span>
      {options ? (
        <select name={name} defaultValue={value} required={required}>
          {options.map((o) => {
            const v = typeof o === "string" ? o : o.value;
            return (
              <option key={v} value={v}>
                {typeof o === "string" ? label(o) : o.label}
              </option>
            );
          })}
        </select>
      ) : (
        <input
          name={name}
          type={type}
          defaultValue={value}
          min={min}
          max={max}
          step={step}
          required={required}
        />
      )}
    </label>
  );
}
function ExecutionCosts() {
  return (
    <>
      <Field
        name="commission"
        title="Commission per fill"
        type="number"
        min={0}
        step={0.01}
        value={0}
      />
      <Field
        name="slippage"
        title="Slippage (basis points)"
        type="number"
        min={0}
        max={1000}
        step={0.1}
        value={5}
      />
      <Field
        name="spread"
        title="Bid/ask spread (basis points)"
        type="number"
        min={0}
        max={1000}
        step={0.1}
        value={0}
      />
      <Field
        name="participation"
        title="Maximum share of bar volume"
        type="number"
        min={0.000001}
        max={1}
        step="any"
        value={0.01}
      />
      <Field name="benchmark" title="Benchmark symbol" value="SPY" />
    </>
  );
}
function Panel({
  title,
  subtitle,
  children,
  className = "",
}: {
  title?: string;
  subtitle?: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={"panel " + className}>
      {(title || subtitle) && (
        <div className="panel-heading">
          {title && <h3>{title}</h3>}
          {subtitle && <p>{subtitle}</p>}
        </div>
      )}
      {children}
    </section>
  );
}
function Table({
  data,
  keys,
}: {
  data: Record<string, Json>[];
  keys: string[];
}) {
  if (!data.length) return <p className="empty">No records yet.</p>;
  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            {keys.map((k) => (
              <th key={k}>{label(k)}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {data.slice(-100).map((row, i) => (
            <tr key={i}>
              {keys.map((k) => (
                <td key={k}>
                  {typeof row[k] === "number"
                    ? (row[k] as number).toLocaleString("en", {
                        maximumFractionDigits: 4,
                      })
                    : typeof row[k] === "object"
                      ? JSON.stringify(row[k])
                      : String(row[k] ?? "—")}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {data.length > 100 && (
        <small>
          Showing the most recent 100 records. Download the complete log for all
          trades.
        </small>
      )}
    </div>
  );
}
function Chart({
  data,
  title = "Portfolio equity",
  benchmark = [],
}: {
  data: Record<string, Json>[];
  title?: string;
  benchmark?: Record<string, Json>[];
}) {
  return title === "Portfolio equity" ? (
    <EquityCharts data={data} benchmark={benchmark} />
  ) : (
    <SeriesChart
      title={title}
      series={[
        {
          name: "Cash balance",
          points: data.map((p) => ({
            x: text(p.timestamp ?? p.date),
            y: number(p.equity ?? p.balance),
          })),
        },
      ]}
    />
  );
}
function Result({ value }: { value: unknown }) {
  const obj = record(value);
  const metrics = record(obj.metrics ?? obj.risk ?? obj.evaluation ?? obj);
  const state = record(obj.state);
  const modelEvaluation = record(obj.model_evaluation);
  const changedCosts = modelEvaluation.cost_settings_changed;
  return (
    <div className="result">
      {obj.metrics && state.equity && obj.engine_version !== 2 && (
        <p className="notice">
          This result was saved with an earlier simulator. Rerun it with the
          corrected accounting engine.
        </p>
      )}
      {obj.checkpoint && obj.observation_version !== 2 && (
        <p className="notice">
          Retrain this checkpoint to use the corrected share valuations.
        </p>
      )}
      {obj.model_evaluation && (
        <p className="notice">
          {text(modelEvaluation.scope)}.{" "}
          {Array.isArray(changedCosts) && changedCosts.length > 0
            ? "Execution settings differ from training."
            : ""}
        </p>
      )}
      {obj.execution_assumptions && (
        <details>
          <summary>Execution assumptions</summary>
          {Object.entries(record(obj.execution_assumptions)).map(
            ([key, value]) => (
              <p key={key}>
                <strong>{label(key)}: </strong>
                {text(value)}
              </p>
            ),
          )}
        </details>
      )}
      {Object.keys(metrics).length > 0 && (
        <div className="metric-strip">
          {Object.entries(metrics)
            .filter(([, v]) => typeof v === "number" || v === null)
            .map(([k, v]) => (
              <div key={k}>
                <small>{label(k)}</small>
                <strong>
                  {typeof v === "number"
                    ? [
                        "total_return",
                        "volatility",
                        "max_drawdown",
                        "historical_var",
                        "expected_shortfall",
                        "annualized_return",
                      ].includes(k)
                      ? (v * 100).toFixed(2) + "%"
                      : v.toFixed(3)
                    : "—"}
                </strong>
              </div>
            ))}
        </div>
      )}
      {obj.weights && (
        <Table
          data={Object.entries(record(obj.weights)).map(([symbol, w]) => ({
            symbol,
            weight: number(w) * 100 + "%",
          }))}
          keys={["symbol", "weight"]}
        />
      )}
      {state.equity && (
        <Chart
          data={rows(state.equity)}
          benchmark={rows(obj.benchmark_curve)}
        />
      )}
      {obj.forecast && (
        <>
          <Chart data={rows(obj.forecast)} title="Projected cash balance" />
          <Table
            data={rows(obj.forecast)}
            keys={[
              "date",
              "net_flow",
              "balance",
              "lower",
              "upper",
              "shortfall",
            ]}
          />
        </>
      )}
      {state.fills && (
        <details>
          <summary>Trade log ({rows(state.fills).length} fills)</summary>
          <Table
            data={rows(state.fills)}
            keys={[
              "timestamp",
              "symbol",
              "side",
              "quantity",
              "price",
              "commission",
            ]}
          />
        </details>
      )}
      {state.orders && (
        <details>
          <summary>Order audit log</summary>
          <Table
            data={rows(state.orders)}
            keys={[
              "submitted_at",
              "symbol",
              "side",
              "quantity",
              "remaining",
              "limit",
              "status",
            ]}
          />
        </details>
      )}
      {obj.benchmark_metrics && (
        <Table
          data={[
            { series: "Strategy", ...record(obj.metrics) },
            { series: "Benchmark", ...record(obj.benchmark_metrics) },
          ]}
          keys={[
            "series",
            "total_return",
            "volatility",
            "max_drawdown",
            "sharpe",
          ]}
        />
      )}
      {obj.pools && (
        <Table
          data={Object.entries(record(obj.pools)).map(([symbol, pool]) => ({
            symbol,
            ...record(pool),
          }))}
          keys={["symbol", "quantity", "acb_cad"]}
        />
      )}
      {obj.dispositions && (
        <Table
          data={rows(obj.dispositions)}
          keys={[
            "timestamp",
            "symbol",
            "quantity",
            "gain_cad",
            "allowable_loss_cad",
            "superficial_loss",
          ]}
        />
      )}
      {obj.harvesting_proposals && (
        <Table
          data={rows(obj.harvesting_proposals)}
          keys={["symbol", "quantity", "estimated_loss_cad", "status"]}
        />
      )}
      {obj.dispositions && obj.report_id && (
        <a href={"/api/reports/" + text(obj.report_id) + "/tax.csv"}>
          Download disposition research CSV ↓
        </a>
      )}
      {obj.provisional === true && (
        <p className="notice">
          This tax result is provisional. Review incomplete records and
          replacement windows.
        </p>
      )}
      {obj.warning && <p className="notice">{text(obj.warning)}</p>}
      {obj.content && (
        <div className="markdown">
          <ReactMarkdown skipHtml>{text(obj.content)}</ReactMarkdown>
        </div>
      )}
      <details>
        <summary>Recorded result and provenance</summary>
        <pre>{JSON.stringify(value, null, 2)}</pre>
      </details>
    </div>
  );
}
export default function Workspace() {
  const [user, setUser] = useState<string | null>(null),
    [checking, setChecking] = useState(true);
  const [section, setSection] = useState<ToolId | null>(null);
  const [conversation, showConversation] = useState(false);
  useEffect(() => {
    function syncLocation() {
      showConversation(window.location.hash === "#assistant");
      setSection(null);
    }
    syncLocation();
    window.addEventListener("popstate", syncLocation);
    return () => window.removeEventListener("popstate", syncLocation);
  }, []);
  const activeSection: CurrentSection = !conversation
    ? "Overview"
    : workspaceSections.find(
        (name) => section && workspaceTools[name].includes(section),
      ) || "Assistant";
  function switchSurface(inChat: boolean) {
    if (inChat !== (window.location.hash === "#assistant")) {
      window.history.pushState(
        null,
        "",
        window.location.pathname +
          window.location.search +
          (inChat ? "#assistant" : ""),
      );
    }
    showConversation(inChat);
    window.scrollTo({ top: 0 });
  }
  function navigate(destination: CurrentSection) {
    if (destination === "Overview") {
      switchSurface(false);
      setSection(null);
      setError("");
    } else {
      openInAssistant(
        destination === "Assistant" ? null : workspaceTools[destination][0],
      );
    }
  }
  const [portfolios, setPortfolios] = useState<Portfolio[]>([]),
    [datasets, setDatasets] = useState<Market[]>([]),
    [strategies, setStrategies] = useState<Strategy[]>([]);
  const [backtests, setBacktests] = useState<RecordData[]>([]),
    [papers, setPapers] = useState<RecordData[]>([]);
  const [signals, setSignals] = useState<RecordData[]>([]),
    [models, setModels] = useState<RecordData[]>([]),
    [documents, setDocuments] = useState<RecordData[]>([]);
  const [reports, setReports] = useState<RecordData[]>([]),
    [jobs, setJobs] = useState<Job[]>([]),
    [cashbook, setCashbook] = useState<Json[]>([]);
  const [health, setHealth] = useState<Record<string, Json>>({}),
    [toolResults, setToolResults] = useState<Partial<Record<ToolId, unknown>>>(
      {},
    ),
    [error, setError] = useState("");
  const jobTools = useRef(new Map<string, ToolId>());
  const result = section ? (toolResults[section] ?? null) : null;
  function setResult(value: unknown, tool = section) {
    if (tool) setToolResults((old) => ({ ...old, [tool]: value }));
  }
  const [busy, setBusy] = useState(false),
    [selectedPortfolio, setPortfolio] = useState(""),
    [selectedDataset, setDataset] = useState("");
  const [allocationMode, setAllocationMode] = useState(false);
  const [simulationResult, setSimulationResult] = useState<unknown>(null);
  const simulationResultsRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (simulationResult && simulationResultsRef.current) {
      const frame = requestAnimationFrame(() =>
        simulationResultsRef.current?.scrollIntoView({
          behavior: "smooth",
          block: "start",
        }),
      );
      return () => cancelAnimationFrame(frame);
    }
  }, [simulationResult]);
  const [useRag, setUseRag] = useState(true);
  const [trainingResult, setTrainingResult] = useState<unknown>(null);
  const [liveJobs, setLiveJobs] = useState<Record<string, Job>>({});
  const trainingResultsRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (trainingResult && trainingResultsRef.current)
      trainingResultsRef.current?.scrollIntoView({
        block: "start",
        behavior: "smooth",
      });
  }, [trainingResult]);
  const [pendingJobs, setPendingJobs] = useState<string[]>([]);
  const [preferences, setPreferences] = useState<{
    watchlist: string[];
    theme: "dark" | "light";
  }>({ watchlist: [], theme: "light" });
  const [themeReady, setThemeReady] = useState(false);
  const [savingTheme, setSavingTheme] = useState(false);
  const deviceTheme = useRef<"dark" | "light" | null>(null);
  useEffect(() => {
    try {
      const stored = localStorage.getItem("quantara-theme");
      if (stored === "light" || stored === "dark") {
        deviceTheme.current = stored;
        setPreferences((v) => ({ ...v, theme: stored }));
      }
    } catch {
      /* Appearance also works when browser storage is unavailable. */
    }
    setThemeReady(true);
  }, []);
  useEffect(() => {
    if (!themeReady) return;
    document.documentElement.dataset.theme = preferences.theme;
    try {
      localStorage.setItem("quantara-theme", preferences.theme);
    } catch {
      /* Optional browser cache. */
    }
  }, [preferences.theme, themeReady]);
  async function toggleTheme() {
    const next = {
      watchlist: preferences.watchlist,
      theme:
        preferences.theme === "light" ? ("dark" as const) : ("light" as const),
    };
    deviceTheme.current = next.theme;
    setPreferences(next);
    if (!user) return;
    setError("");
    setSavingTheme(true);
    setBusy(true);
    try {
      const saved = await api<typeof next>("settings", next, "PUT");
      setPreferences({
        watchlist: saved.watchlist,
        theme: deviceTheme.current || saved.theme,
      });
    } catch {
      setError(
        "Appearance changed on this device, but could not sync to your account. Check that the local service is running.",
      );
    } finally {
      setSavingTheme(false);
      setBusy(false);
    }
  }
  const refresh = useCallback(async () => {
    const [p, d, s, b, a, n, m, r, j, doc, cb, h, prefs, scope] =
      await Promise.all([
        api<Portfolio[]>("portfolios"),
        api<Market[]>("market"),
        api<Strategy[]>("strategies"),
        api<RecordData[]>("backtests"),
        api<RecordData[]>("paper-accounts"),
        api<RecordData[]>("signals"),
        api<RecordData[]>("models"),
        api<RecordData[]>("reports"),
        api<Job[]>("jobs?include_results=false"),
        api<RecordData[]>("documents"),
        api<{ transactions: Json[] }>("cashflow/transactions"),
        api<Record<string, Json>>("health"),
        api<{ watchlist: string[]; theme: "dark" | "light" }>("settings"),
        api<{ portfolio_id?: string; dataset_id?: string; use_rag?: boolean }>(
          "companion/context",
        ),
      ]);
    setPortfolios(p);
    setDatasets(d);
    setStrategies(s);
    setBacktests(b);
    setPapers(a);
    setSignals(n);
    setModels(m);
    setReports(r);
    setJobs(j);
    setDocuments(doc);
    setCashbook(cb.transactions);
    setHealth(h);
    setPreferences({ ...prefs, theme: deviceTheme.current || prefs.theme });
    setPortfolio((v) =>
      p.some((x) => x.id === scope.portfolio_id)
        ? scope.portfolio_id!
        : p.some((portfolio) => portfolio.id === v)
          ? v
          : p[0]?.id || "",
    );
    setDataset((v) =>
      d.some((x) => x.id === scope.dataset_id)
        ? scope.dataset_id!
        : d.some((x) => x.id === v)
          ? v
          : d[0]?.id || "",
    );
    setUseRag(scope.use_rag ?? true);
  }, []);
  useEffect(() => {
    async function bootstrap() {
      try {
        const authenticated = await api<{ username: string }>("auth/me").catch(
          () => null,
        );
        if (!authenticated) return;
        setUser(authenticated.username);
        await refresh();
      } catch (e) {
        setError(e instanceof Error ? e.message : "Workspace could not load.");
      } finally {
        setChecking(false);
      }
    }
    void bootstrap();
  }, [refresh]);
  useEffect(() => {
    if (
      !user ||
      (!pendingJobs.length &&
        !jobs.some((j) => j.status === "running" || j.status === "queued"))
    )
      return;
    let cancelled = false;
    let polling = false;
    const timer = setInterval(async () => {
      if (polling || cancelled) return;
      polling = true;
      try {
        const next = await api<Job[]>("jobs?include_results=false");
        if (cancelled) return;
        const completedSummaries = next.filter(
          (j) =>
            j.status === "complete" &&
            (pendingJobs.includes(j.id) ||
              jobs.some((old) => old.id === j.id && old.status !== "complete")),
        );
        const completed = await Promise.all(
          completedSummaries.map((j) => api<Job>("jobs/" + j.id)),
        );
        if (cancelled) return;
        const failed = next.find(
          (j) =>
            j.status === "failed" &&
            (pendingJobs.includes(j.id) ||
              jobs.some((old) => old.id === j.id && old.status !== "failed")),
        );
        setJobs(next);
        setPendingJobs((ids) =>
          ids.filter(
            (id) =>
              !next.some(
                (j) =>
                  j.id === id &&
                  ["complete", "failed", "cancelled"].includes(j.status),
              ),
          ),
        );
        if (failed) setError(failed.error || "The operation failed.");
        for (const j of completed) {
          const origin = jobTools.current.get(j.id);
          if (origin) setResult(j.result, origin);
          jobTools.current.delete(j.id);
          if (j.operation === "backtest") setSimulationResult(j.result);
          if (j.operation === "train") setTrainingResult(j.result);
        }
        if (completed.length || failed) await refresh();
      } catch (e) {
        if (!cancelled)
          setError(e instanceof Error ? e.message : "Connection lost");
      } finally {
        polling = false;
      }
    }, 1000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [user, jobs, pendingJobs, refresh]);
  async function refreshWorkspace() {
    setError("");
    setBusy(true);
    try {
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Workspace could not refresh.");
    } finally {
      setBusy(false);
    }
  }
  async function act(action: () => Promise<unknown>) {
    setError("");
    setBusy(true);
    try {
      const value = await action();
      const submitted = record(value);
      if (
        typeof submitted.operation === "string" &&
        typeof submitted.id === "string"
      ) {
        if (section) jobTools.current.set(submitted.id, section);
        setPendingJobs((ids) => [...new Set([...ids, text(submitted.id)])]);
        setJobs((existing) => [
          ...existing.filter((j) => j.id !== submitted.id),
          value as Job,
        ]);
        setResult(null);
      } else {
        setResult(value);
      }
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Operation failed");
    } finally {
      setBusy(false);
    }
  }
  async function submit(path: string, body: unknown) {
    return act(() => api(path, body));
  }
  function form(action: (data: FormData) => Promise<unknown>) {
    return (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault();
      const data = new FormData(event.currentTarget);
      void act(() => action(data));
    };
  }
  const get = (d: FormData, k: string) => String(d.get(k) || "");
  const num = (d: FormData, k: string) => Number(d.get(k));
  const split = (s: string) =>
    s
      .toUpperCase()
      .split(/[\s,]+/)
      .filter(Boolean);
  const portfolio = portfolios.find((p) => p.id === selectedPortfolio),
    dataset = datasets.find((d) => d.id === selectedDataset);
  const datasetOptions = datasets.map((d) => ({ value: d.id, label: d.name }));
  const strategyOptions = strategies.map((s) => ({
    value: s.id,
    label: s.name,
  }));
  const equalWeights = Object.fromEntries(
    (Object.keys(portfolio?.balance.holdings || {}).length
      ? Object.keys(portfolio!.balance.holdings)
      : dataset?.symbols || []
    ).map((s, _, a) => [s, 1 / a.length]),
  );
  const active = jobs
    .filter((j) => j.status === "queued" || j.status === "running")
    .map((j) => liveJobs[j.id] || j);
  const watchIds = jobs
    .filter((j) => j.status === "running" || j.status === "queued")
    .map((j) => j.id)
    .sort()
    .join(",");
  useEffect(() => {
    if (!user || !watchIds) return;
    const streams = watchIds.split(",").map((id) => {
      const stream = new EventSource(
        "/api/jobs/" + id + "/events?include_results=false",
      );
      stream.onmessage = (event) => {
        try {
          const job = JSON.parse(event.data) as Job;
          setLiveJobs((old) => ({ ...old, [id]: job }));
          if (["complete", "failed", "cancelled"].includes(job.status))
            stream.close();
        } catch {
          stream.close();
        }
      };
      return stream;
    });
    return () => streams.forEach((stream) => stream.close());
  }, [user, watchIds]);
  const toolJobs = active.filter(
    (job) =>
      job.operation !== "chat" &&
      (jobTools.current.get(job.id) === section ||
        (section === "backtest" && job.operation === "backtest") ||
        (section === "train" && job.operation === "train")),
  );
  const trainingJob = active.find((j) => j.operation === "train");
  const backtestJob = active.find((j) => j.operation === "backtest");
  useEffect(() => {
    if ((section === "train" || section === "models") && trainingJob)
      trainingResultsRef.current?.scrollIntoView({
        block: "start",
        behavior: "smooth",
      });
  }, [section, trainingJob?.id]);
  const lastTest = backtests.at(-1);
  async function fileChange(
    path: string,
    file: File | undefined,
    options?: object,
  ) {
    if (file) await act(() => upload(path, file, options));
  }
  async function connectSandbox() {
    return act(async () => {
      const value = await api<{ link_token: string }>(
        "cashflow/plaid/link-token",
        {},
      );
      if (!window.Plaid)
        await new Promise<void>((resolve, reject) => {
          const script = document.createElement("script");
          script.src =
            "https://cdn.plaid.com/link/v2/stable/link-initialize.js";
          script.onload = () => resolve();
          script.onerror = () => reject(new Error("Plaid Link could not load"));
          document.head.appendChild(script);
        });
      return new Promise((resolve) => {
        const handler = window.Plaid!.create({
          token: value.link_token,
          onSuccess: (token) => {
            void api<{ item_id: string }>("cashflow/plaid/exchange", {
              public_token: token,
            })
              .then((item) =>
                api("cashflow/plaid/" + item.item_id + "/sync", {}),
              )
              .then(resolve)
              .catch((e) => {
                setError(
                  e instanceof Error ? e.message : "Sandbox sync failed",
                );
                resolve(null);
              })
              .finally(() => handler.destroy());
          },
          onExit: () => {
            handler.destroy();
            resolve(null);
          },
        });
        handler.open();
      });
    });
  }
  async function changeContext(
    field: "portfolio_id" | "dataset_id" | "use_rag",
    value: string | boolean,
  ) {
    try {
      await api("companion/context", { [field]: value }, "PUT");
      if (field === "portfolio_id") setPortfolio(String(value));
      if (field === "dataset_id") setDataset(String(value));
      if (field === "use_rag") setUseRag(Boolean(value));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Context could not be saved.");
    }
  }
  function openInAssistant(next: ToolId | null) {
    switchSurface(true);
    selectSection(next);
  }
  function selectSection(next: ToolId | null) {
    setSection(next);
    if (next === "risk") setAllocationMode(false);
    setError("");
  }
  if (checking)
    return (
      <main className="login">
        <div className="brand">
          <span>Quantara</span>
        </div>
        <p>Opening your workspace…</p>
      </main>
    );
  if (!user)
    return (
      <main className="login">
        <div className="login-theme">
          <ThemeSwitch
            theme={preferences.theme}
            onChange={() => void toggleTheme()}
          />
        </div>
        <div className="login-card">
          <div className="brand">
            <span>Quantara</span>
          </div>
          <p className="eyebrow">LOCAL-FIRST RESEARCH</p>
          <h1>
            Make room for
            <br />
            better questions.
          </h1>
          <p>
            Portfolios, strategy simulation and grounded AI in one research
            workspace.
          </p>
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              const data = new FormData(e.currentTarget);
              setBusy(true);
              setError("");
              try {
                const v = await api<{ username: string }>("auth/login", {
                  username: get(data, "username"),
                  password: get(data, "password"),
                });
                await refresh();
                setUser(v.username);
              } catch (e) {
                setError(e instanceof Error ? e.message : "Sign-in failed");
              } finally {
                setBusy(false);
              }
            }}
          >
            <Field name="username" title="Username" value="demo" />
            <Field name="password" title="Password" type="password" value="" />
            {error && (
              <p role="alert" className="error">
                {error}
              </p>
            )}
            <button disabled={busy} className="primary">
              {busy ? "Signing in…" : "Enter workspace →"}
            </button>
          </form>
          <small>Use the credentials generated in your local .env file.</small>
        </div>
        <div className="login-art">
          <span className="orbit one" />
          <span className="orbit two" />
          <span className="orbit three" />
          <div>
            Ideas.
            <br />
            Evidence.
            <br />
            <em>Perspective.</em>
          </div>
        </div>
      </main>
    );
  return (
    <div
      className={"current-shell" + (conversation ? " conversation-shell" : "")}
    >
      <a
        className="skip-link"
        href="#workspace-content"
        onClick={(event) => {
          event.preventDefault();
          document.getElementById("workspace-content")?.focus();
        }}
      >
        Skip to content
      </a>
      <header className="current-header">
        <div className="current-top-row">
          <button
            type="button"
            className="brand current-brand"
            onClick={() => navigate("Overview")}
            aria-label="Quantara overview"
          >
            Quantara
          </button>
          <div className="current-group-nav" aria-label="Workspace groups">
            {(
              [
                ["Portfolio", "Overview", ["Overview", "Portfolio"]],
                [
                  "Research",
                  "Strategies",
                  ["Strategies", "Models", "Assistant"],
                ],
                ["Simulation", "Simulator", ["Simulator", "Paper trading"]],
                ["Markets", "Market data", ["Market data", "Signals"]],
                ["Insights", "Cash flow", ["Cash flow", "Tax research"]],
              ] as [string, CurrentSection, CurrentSection[]][]
            ).map(([name, destination, members]) => (
              <button
                type="button"
                key={name}
                aria-label={"Open " + name + " workspace"}
                aria-pressed={members.includes(activeSection)}
                onClick={() => navigate(destination)}
              >
                {name}
              </button>
            ))}
          </div>
          <button
            className="current-companion-link"
            type="button"
            aria-label="Ask Quantara"
            onClick={() => navigate("Assistant")}
          >
            <img src="/marmot/portrait.webp" alt="" width="32" height="36" />
            Ask Quantara
          </button>
          <details
            className="current-account"
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                e.currentTarget.open = false;
                e.currentTarget.querySelector("summary")?.focus();
              }
            }}
          >
            <summary aria-label="Account menu">
              <span className="avatar">{user.slice(0, 2).toUpperCase()}</span>
              <span aria-hidden="true">⌄</span>
            </summary>
            <div className="current-account-panel">
              <strong>{user}</strong>
              <small>Research account · Virtual orders only</small>
              <ThemeSwitch
                theme={preferences.theme}
                onChange={() => void toggleTheme()}
                disabled={savingTheme || busy}
              />
              <button
                type="button"
                disabled={busy}
                onClick={() => void refreshWorkspace()}
              >
                ↻ Refresh
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  setError("");
                  try {
                    await api("auth/logout", {});
                    setUser(null);
                    switchSurface(false);
                    setSection(null);
                    setToolResults({});
                    jobTools.current.clear();
                    setSimulationResult(null);
                    setTrainingResult(null);
                    setJobs([]);
                    setPendingJobs([]);
                    setLiveJobs({});
                    setPortfolio("");
                    setDataset("");
                  } catch (e) {
                    setError(
                      e instanceof Error ? e.message : "Sign-out failed.",
                    );
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Sign out
              </button>
              <div className="model-status">
                <i className={health.model_ready ? "online" : ""} />
                <div>
                  <strong>Local intelligence</strong>
                  <small>
                    {health.model_ready
                      ? text(health.model)
                      : "Model offline · calculations ready"}
                  </small>
                </div>
              </div>
            </div>
          </details>
        </div>
        <nav aria-label="Workspace" className="current-tool-nav">
          {workspaceSections.map((s) => (
            <button
              type="button"
              key={s}
              aria-label={
                s === "Assistant" ? "Assistant · Quantara conversation" : s
              }
              aria-current={activeSection === s ? "page" : undefined}
              className={activeSection === s ? "selected" : ""}
              onClick={() => navigate(s)}
            >
              {s}
              {s === "Paper trading" &&
                papers.some((p) => p.status === "running") && (
                  <span
                    className="current-running"
                    aria-label="Running accounts"
                  >
                    {" "}
                    · Running
                  </span>
                )}
            </button>
          ))}
        </nav>
      </header>
      <main
        className={conversation ? "current-main field-main" : "current-main"}
        id="workspace-content"
        tabIndex={-1}
      >
        {error && (
          <div className="error global-error" role="alert">
            {error}
            <button onClick={() => setError("")} aria-label="Dismiss error">
              ×
            </button>
          </div>
        )}
        {!conversation && (
          <>
            <CurrentHero
              portfolios={portfolios}
              portfolio={portfolio}
              onSelect={(id) => void changeContext("portfolio_id", id)}
            />
            <div className="content current-content current-overview-content">
              <CurrentOverview
                portfolio={portfolio}
                watchlist={preferences.watchlist}
                backtests={backtests}
                reports={reports}
                datasetCount={datasets.length}
                strategyCount={strategies.length}
                busy={busy}
                onNavigate={navigate}
                onDemo={() => void submit("demo", {})}
                onWatchlist={() => openInAssistant("watchlist")}
                onPortfolioAction={(action) =>
                  openInAssistant(
                    action === "risk"
                      ? "risk"
                      : portfolio
                        ? "ledger"
                        : "portfolio-create",
                  )
                }
                simulation={
                  <>
                    {lastTest && (
                      <p className="current-experiment-name">
                        {text(lastTest.name)}
                      </p>
                    )}
                    {lastTest && lastTest.engine_version !== 2 && (
                      <p className="notice">
                        Earlier simulator result. Rerun this experiment with the
                        corrected engine.
                      </p>
                    )}
                    <SeriesChart
                      title="Simulated equity"
                      series={[
                        {
                          name: "Strategy",
                          points: rows(record(lastTest?.state).equity).map(
                            (p) => ({
                              x: text(p.timestamp ?? p.date),
                              y: number(p.equity),
                            }),
                          ),
                        },
                        {
                          name: "Benchmark",
                          points: rows(lastTest?.benchmark_curve).map((p) => ({
                            x: text(p.timestamp ?? p.date),
                            y: number(p.equity),
                          })),
                        },
                      ]}
                    />
                  </>
                }
              />
              <footer>
                <span className="current-footer-brand">
                  Quantara <small>Invest with intention.</small>
                </span>
                <span>
                  Local-first · Reproducible history · Virtual execution
                </span>
              </footer>
            </div>
          </>
        )}
        <div hidden={!conversation} className="conversation-surface">
          <FieldChat
            key={user}
            visible={conversation}
            activeAction={section}
            onAction={selectSection}
            jobs={jobs.map((j) =>
              j.status === "queued" || j.status === "running"
                ? liveJobs[j.id] || j
                : j,
            )}
            onJob={(j) => {
              setJobs((old) => [...old.filter((x) => x.id !== j.id), j]);
              setPendingJobs((ids) => [...new Set([...ids, j.id])]);
            }}
            portfolio={selectedPortfolio}
            dataset={selectedDataset}
            useRag={useRag}
            contextControls={
              <>
                <label>
                  Portfolio
                  <select
                    value={selectedPortfolio}
                    onChange={(e) =>
                      void changeContext("portfolio_id", e.target.value)
                    }
                  >
                    {portfolios.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Market history
                  <select
                    value={selectedDataset}
                    onChange={(e) =>
                      void changeContext("dataset_id", e.target.value)
                    }
                  >
                    {datasets.map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  <input
                    type="checkbox"
                    checked={useRag}
                    onChange={(e) =>
                      void changeContext("use_rag", e.target.checked)
                    }
                  />{" "}
                  Search document library
                </label>
              </>
            }
            modelStatus={
              health.model_ready
                ? text(health.model) +
                  " · " +
                  number(health.context_tokens) / 1024 +
                  "K context"
                : "Local workspace · research tools available"
            }
            render={(v) => <Result value={v} />}
            onFile={async (f) => {
              await upload("documents/pdf", f);
              await refresh();
            }}
          >
            {toolJobs.length > 0 && (
              <div className="job-list">
                {toolJobs.map((j) => (
                  <div className="job" key={j.id}>
                    <div>
                      <strong>{label(j.operation)}</strong>
                      <span>{j.message}</span>
                    </div>
                    <progress max="1" value={j.progress} />
                    <button
                      onClick={() =>
                        void submit("jobs/" + j.id + "/cancel", {})
                      }
                    >
                      Cancel
                    </button>
                  </div>
                ))}
              </div>
            )}
            {section === "holdings" && (
              <>
                <Holdings
                  portfolios={portfolios}
                  portfolio={portfolio}
                  onSelect={(id) => void changeContext("portfolio_id", id)}
                  open={selectSection}
                />
              </>
            )}
            {section === "portfolio-create" && (
              <>
                <Panel subtitle="Start with a cash deposit, then import your transactions.">
                  <form
                    onSubmit={form((d) =>
                      api("portfolios", {
                        name: get(d, "name"),
                        currency: get(d, "currency"),
                        transactions: [
                          {
                            external_id: crypto.randomUUID(),
                            timestamp: new Date().toISOString(),
                            type: "deposit",
                            amount: num(d, "capital"),
                            currency: get(d, "currency"),
                          },
                        ],
                      }),
                    )}
                  >
                    <Field
                      name="name"
                      title="Portfolio name"
                      value="My research portfolio"
                    />
                    <Field
                      name="currency"
                      title="Account currency"
                      value="USD"
                      options={["USD", "CAD"]}
                    />
                    <Field
                      name="capital"
                      title="Initial cash"
                      type="number"
                      min={1}
                      value={100000}
                    />
                    <button className="primary" disabled={busy}>
                      Create portfolio
                    </button>
                  </form>
                </Panel>
              </>
            )}
            {section === "ledger" && (
              <>
                {portfolio ? (
                  <>
                    {" "}
                    <label className="field">
                      <span>Active portfolio</span>
                      <select
                        value={selectedPortfolio}
                        onChange={(e) =>
                          void changeContext("portfolio_id", e.target.value)
                        }
                      >
                        {portfolios.map((p) => (
                          <option key={p.id} value={p.id}>
                            {p.name}
                          </option>
                        ))}
                      </select>
                    </label>{" "}
                    <label className="file">
                      Import transaction CSV
                      <input
                        type="file"
                        accept=".csv"
                        onChange={(e) =>
                          void fileChange(
                            "portfolios/" + portfolio.id + "/csv",
                            e.target.files?.[0],
                          )
                        }
                      />
                    </label>
                    <small>
                      Columns: external_id, timestamp (with timezone), type,
                      symbol, quantity, price, amount, fee, currency, fx_cad,
                      account, account_type, affiliated.
                    </small>{" "}
                    {portfolio && (
                      <Panel title="Transaction ledger">
                        <Table
                          data={
                            portfolio.transactions as unknown as Record<
                              string,
                              Json
                            >[]
                          }
                          keys={[
                            "timestamp",
                            "type",
                            "symbol",
                            "quantity",
                            "price",
                            "amount",
                            "fee",
                            "fx_cad",
                          ]}
                        />
                      </Panel>
                    )}
                  </>
                ) : (
                  <div className="tool-empty">
                    <p>Create a portfolio before importing transactions.</p>
                    <div className="tool-links">
                      <button
                        type="button"
                        onClick={() => selectSection("portfolio-create")}
                      >
                        Create a portfolio
                      </button>
                    </div>
                  </div>
                )}
              </>
            )}
            {section === "risk" && (
              <>
                {!dataset && (
                  <div className="tool-empty">
                    <p>Add price history to run an analysis.</p>
                    <div className="tool-links">
                      <button onClick={() => selectSection("market-import")}>
                        {" "}
                        Import price history
                      </button>
                    </div>
                  </div>
                )}
                <Panel subtitle="Equal-weight risk research and allocation proposals from selected market history.">
                  <form
                    className="form-grid"
                    onSubmit={form((d) =>
                      api(
                        get(d, "analysis") === "risk"
                          ? "risk"
                          : "portfolios/optimize",
                        get(d, "analysis") === "risk"
                          ? {
                              dataset_id: selectedDataset,
                              weights: equalWeights,
                            }
                          : {
                              dataset_id: selectedDataset,
                              method: get(d, "method"),
                              holdings: equalWeights,
                              max_weight: num(d, "cap"),
                              views: Object.fromEntries(
                                get(d, "views")
                                  .split(",")
                                  .filter(Boolean)
                                  .map((v) => {
                                    const [s, w] = v.trim().split("=");
                                    return [s.toUpperCase(), Number(w)];
                                  }),
                              ),
                            },
                      ),
                    )}
                  >
                    <label className="field">
                      <span>Market history</span>
                      <select
                        value={selectedDataset}
                        onChange={(e) =>
                          void changeContext("dataset_id", e.target.value)
                        }
                      >
                        {datasetOptions.map((o) => (
                          <option key={o.value} value={o.value}>
                            {o.label}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="field">
                      <span>Analysis</span>
                      <select
                        name="analysis"
                        value={allocationMode ? "optimize" : "risk"}
                        onChange={(event) =>
                          setAllocationMode(event.target.value === "optimize")
                        }
                      >
                        <option value="risk">Portfolio risk</option>
                        <option value="optimize">Optimize allocation</option>
                      </select>
                    </label>
                    {allocationMode && (
                      <>
                        <Field
                          name="method"
                          title="Allocation method"
                          options={methods}
                        />
                        <Field
                          name="cap"
                          title="Maximum asset weight"
                          type="number"
                          min={0.01}
                          max={1}
                          step={0.01}
                          value={1}
                        />
                        <Field
                          name="views"
                          title="Annual return views (Black–Litterman)"
                          value=""
                          required={false}
                        />
                      </>
                    )}
                    <button className="primary" disabled={busy || !dataset}>
                      Run analysis
                    </button>
                  </form>
                  <small>
                    Risk uses equal weights over recorded holdings (or dataset
                    symbols when no holdings exist).{" "}
                    {allocationMode && "Return views use AAPL=0.08,MSFT=0.06."}
                  </small>
                </Panel>
              </>
            )}
            {section === "watchlist" && (
              <>
                <Panel subtitle="Saved symbols for your research workspace.">
                  <form
                    className="form-grid"
                    onSubmit={form((d) =>
                      api(
                        "settings",
                        {
                          watchlist: [...new Set(split(get(d, "watchlist")))],
                          theme: preferences.theme,
                        },
                        "PUT",
                      ),
                    )}
                  >
                    <Field
                      key={preferences.watchlist.join(",")}
                      name="watchlist"
                      title="Watchlist symbols"
                      value={preferences.watchlist.join(",")}
                      required={false}
                    />
                    <button className="primary" disabled={busy}>
                      Save watchlist
                    </button>
                  </form>
                </Panel>
              </>
            )}
            {section === "market-library" && (
              <>
                <Panel subtitle="Fixture labels and provider coverage travel with every result.">
                  <Table
                    data={datasets as unknown as Record<string, Json>[]}
                    keys={[
                      "name",
                      "interval",
                      "source",
                      "fixture",
                      "start",
                      "end",
                      "bars_count",
                      "coverage",
                    ]}
                  />
                </Panel>
                <div className="tool-links">
                  <button
                    type="button"
                    onClick={() => selectSection("market-import")}
                  >
                    Import CSV
                  </button>
                  <button
                    type="button"
                    onClick={() => selectSection("market-fetch")}
                  >
                    Fetch prices
                  </button>
                </div>
              </>
            )}
            {section === "market-fetch" && (
              <>
                <Panel>
                  <form
                    className="form-grid"
                    onSubmit={form((d) =>
                      api("market/fetch", {
                        symbols: split(get(d, "symbols")),
                        start: get(d, "start") + "T00:00:00Z",
                        end: get(d, "end") + "T00:00:00Z",
                        interval: get(d, "interval"),
                        provider: get(d, "provider"),
                      }),
                    )}
                  >
                    <Field
                      name="symbols"
                      title="Symbols"
                      value="AAPL,MSFT,SPY"
                    />
                    <Field
                      name="provider"
                      title="Provider"
                      options={["yahoo", "alpaca"]}
                    />
                    <Field
                      name="start"
                      title="From"
                      type="date"
                      value="2024-01-01"
                    />
                    <Field
                      name="end"
                      title="Until (exclusive)"
                      type="date"
                      value="2025-01-01"
                    />
                    <Field
                      name="interval"
                      title="Bar interval"
                      options={["1d", "1m", "5m"]}
                    />
                    <button className="primary" disabled={busy}>
                      Fetch history
                    </button>
                  </form>
                  <small>
                    Yahoo intraday coverage is limited. Alpaca needs backend
                    credentials and uses IEX coverage.
                  </small>
                </Panel>
                <div className="tool-links">
                  <button
                    type="button"
                    onClick={() => selectSection("market-library")}
                  >
                    Browse saved datasets
                  </button>
                </div>
              </>
            )}
            {section === "market-import" && (
              <>
                <Panel subtitle="Raw, aligned OHLCV bars and explicit corporate actions.">
                  <form
                    onSubmit={form(async (d) => {
                      const file = d.get("file") as File;
                      return upload("market/csv", file, {
                        name: get(d, "name"),
                        interval: get(d, "interval"),
                        source: get(d, "source"),
                        coverage: get(d, "coverage"),
                      });
                    })}
                  >
                    <Field
                      name="name"
                      title="Dataset name"
                      value="Imported history"
                    />
                    <Field
                      name="interval"
                      title="Interval"
                      options={["1d", "1m", "5m"]}
                    />
                    <Field name="source" title="Source" value="csv-research" />
                    <Field
                      name="coverage"
                      title="Coverage notes"
                      value="User-supplied raw bars"
                    />
                    <Field name="file" title="Bar CSV" type="file" />
                    <button className="primary" disabled={busy}>
                      Validate and import
                    </button>
                  </form>
                  <small>
                    Columns: timestamp,symbol,open,high,low,close,volume. Import
                    actions with the full dataset JSON API.
                  </small>
                </Panel>
                <div className="tool-links">
                  <button
                    type="button"
                    onClick={() => selectSection("market-library")}
                  >
                    Browse saved datasets
                  </button>
                </div>
              </>
            )}
            {section === "strategies" && (
              <>
                <Panel>
                  <Table
                    data={strategies as unknown as Record<string, Json>[]}
                    keys={[
                      "name",
                      "type",
                      "symbols",
                      "fast",
                      "slow",
                      "rebalance_every",
                    ]}
                  />
                </Panel>
                <div className="tool-links">
                  <button
                    type="button"
                    onClick={() => selectSection("strategy-create")}
                  >
                    Create a strategy
                  </button>
                </div>
              </>
            )}
            {section === "strategy-create" && (
              <>
                <Panel subtitle="Rules are validated before they can execute.">
                  <form
                    className="form-grid"
                    onSubmit={form((d) =>
                      api("strategies", {
                        name: get(d, "name"),
                        type: get(d, "type"),
                        symbols: split(get(d, "symbols")),
                        fast: num(d, "fast"),
                        slow: num(d, "slow"),
                        rebalance_every: num(d, "rebalance"),
                        method: get(d, "method"),
                        rsi_buy: num(d, "rsi_buy"),
                        rsi_sell: num(d, "rsi_sell"),
                        sentiment_threshold: num(d, "threshold"),
                        ...(get(d, "limit")
                          ? { limit_offset_bps: num(d, "limit") }
                          : {}),
                        ...(get(d, "model_id")
                          ? { model_id: get(d, "model_id") }
                          : {}),
                      }),
                    )}
                  >
                    <Field
                      name="name"
                      title="Strategy name"
                      value="Moving average research"
                    />
                    <Field
                      name="type"
                      title="Rule template"
                      value="sma"
                      options={[
                        "buy_hold",
                        "sma",
                        "rsi",
                        "momentum",
                        "rebalance",
                        "sentiment",
                        "rl",
                      ]}
                    />
                    <Field name="symbols" title="Symbols" value="AAPL,MSFT" />
                    <Field
                      name="fast"
                      title="Fast / RSI window (bars)"
                      type="number"
                      min={2}
                      value={10}
                    />
                    <Field
                      name="slow"
                      title="Slow / momentum window (bars)"
                      type="number"
                      min={3}
                      value={30}
                    />
                    <Field
                      name="rebalance"
                      title="Rebalance every (bars)"
                      type="number"
                      min={1}
                      value={20}
                    />
                    <Field
                      name="method"
                      title="Rebalance allocation"
                      options={methods.filter((m) => m !== "black_litterman")}
                    />
                    <Field
                      name="rsi_buy"
                      title="RSI buy threshold"
                      type="number"
                      min={0}
                      max={100}
                      value={30}
                    />
                    <Field
                      name="rsi_sell"
                      title="RSI sell threshold"
                      type="number"
                      min={0}
                      max={100}
                      value={70}
                    />
                    <Field
                      name="threshold"
                      title="Sentiment threshold"
                      type="number"
                      min={-1}
                      max={1}
                      step={0.01}
                      value={0.2}
                    />
                    <Field
                      name="limit"
                      title="Limit offset (bps, blank for market)"
                      type="number"
                      min={0}
                      required={false}
                    />
                    <Field
                      name="model_id"
                      title="Trained policy"
                      required={false}
                      options={[
                        { value: "", label: "No policy" },
                        ...models.map((m) => ({
                          value: m.id,
                          label:
                            text(m.name) +
                            (m.observation_version !== 2
                              ? " · Retrain required"
                              : ""),
                        })),
                      ]}
                    />
                    <button className="primary" disabled={busy}>
                      Save strategy
                    </button>
                  </form>
                </Panel>
              </>
            )}
            {section === "backtest" && (
              <>
                {(!datasets.length || !strategies.length) && (
                  <div className="tool-empty">
                    <p>
                      Choose a price history and a strategy to run a backtest.
                    </p>
                    <div className="tool-links">
                      <button
                        type="button"
                        onClick={() => selectSection("market-import")}
                      >
                        Import prices
                      </button>
                      <button
                        type="button"
                        onClick={() => selectSection("strategy-create")}
                      >
                        Create a strategy
                      </button>
                      <button
                        type="button"
                        onClick={() => selectSection("demo")}
                      >
                        Try demo data
                      </button>
                    </div>
                  </div>
                )}
                <Panel>
                  {" "}
                  <form
                    className="form-grid"
                    onSubmit={form((d) =>
                      api("backtests", {
                        dataset_id: get(d, "dataset_id"),
                        strategy_id: get(d, "strategy_id"),
                        capital: num(d, "capital"),
                        commission: num(d, "commission"),
                        slippage_bps: num(d, "slippage"),
                        spread_bps: num(d, "spread"),
                        participation: num(d, "participation"),
                        benchmark: get(d, "benchmark"),
                        evaluation: get(d, "evaluation"),
                      }),
                    )}
                  >
                    <Field
                      name="dataset_id"
                      title="History"
                      options={datasetOptions}
                    />
                    <Field
                      name="strategy_id"
                      title="Strategy"
                      options={strategyOptions}
                    />
                    <Field
                      name="capital"
                      title="Initial USD capital"
                      type="number"
                      min={1}
                      value={100000}
                    />{" "}
                    <Field
                      name="evaluation"
                      title="Evaluation period"
                      options={["full", "test", "walk_forward"]}
                    />
                    <details className="tool-advanced">
                      <summary>Execution settings</summary>
                      <div className="form-grid">
                        <ExecutionCosts />
                      </div>
                    </details>{" "}
                    <button
                      className="primary"
                      disabled={
                        busy ||
                        !strategies.length ||
                        !datasets.length ||
                        active.some((j) => j.operation === "backtest")
                      }
                    >
                      {active.some((j) => j.operation === "backtest")
                        ? "Simulation running…"
                        : "Run simulation →"}
                    </button>
                  </form>
                  <small>
                    Chronological split: 60% training, 20% validation, 20% test.
                    Walk-forward summarizes consecutive test windows using fixed
                    rules, without retraining.
                  </small>
                </Panel>
              </>
            )}
            {section === "experiments" && (
              <>
                {!backtests.length ? (
                  <div className="tool-empty">
                    <p>Your saved backtests will appear here.</p>
                    <div className="tool-links">
                      <button
                        type="button"
                        onClick={() => selectSection("backtest")}
                      >
                        Run a backtest
                      </button>
                    </div>
                  </div>
                ) : (
                  <Panel>
                    <div className="experiment-list">
                      {[...backtests].reverse().map((b) => (
                        <button
                          key={b.id}
                          onClick={() => setSimulationResult(b)}
                        >
                          <Icon name="Simulator" />
                          <span>
                            <strong>{text(b.name)}</strong>
                            <small>
                              {b.fixture ? "Synthetic fixture" : text(b.source)}{" "}
                              · {text(b.evaluation)}
                              {b.engine_version !== 2 && " · Rerun required"}
                            </small>
                          </span>
                          <b>
                            {(
                              number(record(b.metrics).total_return) * 100
                            ).toFixed(2)}
                            %
                          </b>{" "}
                        </button>
                      ))}
                    </div>
                  </Panel>
                )}
              </>
            )}
            {((section === "backtest" && (backtestJob || simulationResult)) ||
              (section === "experiments" && lastTest)) && (
              <div ref={simulationResultsRef} style={{ scrollMarginTop: 120 }}>
                <Panel
                  title="Simulation results"
                  subtitle="Historical replay results are saved automatically."
                >
                  {active.some((j) => j.operation === "backtest") && (
                    <p role="status">
                      Simulation running. Replaying historical bars…
                    </p>
                  )}
                  {rows(record(backtestJob?.details).equity).length > 1 && (
                    <Chart
                      data={rows(record(backtestJob?.details).equity)}
                      title="Live replay portfolio value"
                    />
                  )}
                  {error && <p role="alert">{error}</p>}
                  {simulationResult || lastTest ? (
                    (() => {
                      const saved = record(simulationResult || lastTest);
                      return (
                        <>
                          <p role="status">
                            {backtestJob
                              ? "Previous saved simulation"
                              : simulationResult
                                ? "Simulation complete"
                                : "Latest saved simulation"}
                            : {text(saved.name)} ·{" "}
                            {saved.fixture
                              ? "Synthetic fixture"
                              : text(saved.source)}
                          </p>
                          <p>
                            {text(record(saved.period).start).slice(0, 10)} →{" "}
                            {text(record(saved.period).end).slice(0, 10)}
                          </p>
                          <p>
                            Benchmark return:{" "}
                            {(
                              number(
                                record(saved.benchmark_metrics).total_return,
                              ) * 100
                            ).toFixed(2)}
                            %. {text(record(saved.benchmark_comparison).scope)}
                          </p>
                          <Result value={saved} />
                          <a
                            href={
                              "/api/backtests/" + text(saved.id) + "/trades.csv"
                            }
                          >
                            Download full trade log CSV ↓
                          </a>
                        </>
                      );
                    })()
                  ) : (
                    <p className="empty">No saved simulation yet.</p>
                  )}
                </Panel>
              </div>
            )}
            {section === "paper-create" && (
              <>
                {(!datasets.length || !strategies.length) && (
                  <div className="tool-empty">
                    <p>
                      A virtual account needs a price history and a strategy.
                    </p>
                    <div className="tool-links">
                      <button onClick={() => selectSection("market-import")}>
                        {" "}
                        Import price history
                      </button>
                      <button onClick={() => selectSection("strategy-create")}>
                        {" "}
                        Create a strategy
                      </button>
                    </div>
                  </div>
                )}
                <Panel subtitle="Replay imported bars or poll arriving provider bars.">
                  <form
                    className="form-grid"
                    onSubmit={form((d) =>
                      api("paper-accounts", {
                        name: get(d, "name"),
                        mode: get(d, "mode"),
                        feed: get(d, "feed"),
                        config: {
                          dataset_id: get(d, "dataset_id"),
                          strategy_id: get(d, "strategy_id"),
                          capital: num(d, "capital"),
                          commission: num(d, "commission"),
                          slippage_bps: num(d, "slippage"),
                          spread_bps: num(d, "spread"),
                          participation: num(d, "participation"),
                          benchmark: get(d, "benchmark"),
                        },
                      }),
                    )}
                  >
                    <Field
                      name="name"
                      title="Account name"
                      value="Strategy paper account"
                    />
                    <Field
                      name="dataset_id"
                      title="History / warmup"
                      options={datasetOptions}
                    />
                    <Field
                      name="strategy_id"
                      title="Strategy"
                      options={strategyOptions}
                    />
                    <Field
                      name="mode"
                      title="Mode"
                      options={["replay", "forward"]}
                    />
                    <Field
                      name="feed"
                      title="Forward provider"
                      options={["alpaca", "yahoo"]}
                    />
                    <Field
                      name="capital"
                      title="Initial USD cash"
                      type="number"
                      min={1}
                      value={100000}
                    />
                    <ExecutionCosts />
                    <button className="primary" disabled={busy}>
                      Create account
                    </button>
                  </form>
                  <small>
                    Forward mode requires raw provider history. In native
                    development, use Poll arriving bars. Docker's worker polls
                    running accounts every minute.
                  </small>
                </Panel>
                <div className="tool-links">
                  <button type="button" onClick={() => selectSection("paper")}>
                    Manage paper accounts
                  </button>
                </div>
              </>
            )}
            {section === "paper" && (
              <>
                {!papers.length && <p>No virtual accounts yet.</p>}{" "}
                <div className="grid">
                  {papers.map((p) => (
                    <Panel
                      key={p.id}
                      title={text(p.name)}
                      subtitle={
                        label(text(p.mode)) + " · " + label(text(p.status))
                      }
                    >
                      <div className="balance">
                        <small>Cash remaining</small>
                        <strong>{money(number(record(p.state).cash))}</strong>
                      </div>
                      {p.stale && (
                        <p className="notice">
                          Feed is stale. Review the most recent provider
                          timestamp.
                        </p>
                      )}
                      <p className="muted">
                        Last event:{" "}
                        {text(p.last_feed_timestamp) || "Waiting to start"}
                      </p>
                      <div className="button-row">
                        {(["start", "pause", "resume", "stop"] as const).map(
                          (action) => (
                            <button
                              key={action}
                              disabled={
                                busy ||
                                (action === "start"
                                  ? p.status !== "created"
                                  : action === "pause"
                                    ? p.status !== "running"
                                    : action === "resume"
                                      ? p.status !== "paused"
                                      : p.status === "stopped")
                              }
                              onClick={() =>
                                void submit(
                                  "paper-accounts/" + p.id + "/control",
                                  { action },
                                )
                              }
                            >
                              {label(action)}
                            </button>
                          ),
                        )}
                        <button
                          className="primary"
                          disabled={busy || p.status !== "running"}
                          onClick={() =>
                            void submit(
                              "paper-accounts/" +
                                p.id +
                                (p.mode === "replay" ? "/step" : "/poll"),
                              p.mode === "replay" ? { bars: 20 } : {},
                            )
                          }
                        >
                          {p.mode === "replay"
                            ? "Replay 20 bars"
                            : "Poll arriving bars"}
                        </button>
                        <button onClick={() => setResult(p)}>
                          Inspect orders
                        </button>
                      </div>
                    </Panel>
                  ))}
                </div>
                <div className="tool-links">
                  <button
                    type="button"
                    onClick={() => selectSection("paper-create")}
                  >
                    Create a paper account
                  </button>
                </div>
              </>
            )}
            {section === "headline" && (
              <>
                <Panel subtitle="Local classifiers remain separate from Qwen.">
                  <form
                    onSubmit={form((d) =>
                      api("signals/import", {
                        method: get(d, "method"),
                        items: [
                          {
                            external_id: crypto.randomUUID(),
                            timestamp: get(d, "timestamp") + "Z",
                            available_at: get(d, "timestamp") + "Z",
                            symbols: split(get(d, "symbols")),
                            text: get(d, "text"),
                            source: "manual-research",
                          },
                        ],
                      }),
                    )}
                  >
                    <Field name="symbols" title="Symbols" value="AAPL" />
                    <Field
                      name="timestamp"
                      title="Available at (UTC)"
                      type="datetime-local"
                      value="2024-06-03T14:30"
                    />
                    <label className="field">
                      <span>Headline / public post</span>
                      <textarea
                        name="text"
                        required
                        placeholder="Paste the timestamped source text…"
                      />
                    </label>
                    <Field
                      name="method"
                      title="Classifier"
                      options={["baseline", "distilbert"]}
                    />
                    <button className="primary" disabled={busy}>
                      Classify and record
                    </button>
                  </form>
                  <label className="file">
                    Import timestamped news CSV
                    <input
                      type="file"
                      accept=".csv"
                      onChange={(e) =>
                        void fileChange("signals/csv", e.target.files?.[0], {
                          method: "baseline",
                        })
                      }
                    />
                  </label>
                </Panel>
                <div className="tool-links">
                  <button
                    type="button"
                    onClick={() => selectSection("signals")}
                  >
                    Browse saved signals
                  </button>
                </div>
              </>
            )}
            {section === "signal-evaluate" && (
              <>
                <Panel subtitle="Labels crossing the train/test boundary are purged.">
                  <form
                    onSubmit={form((d) =>
                      api("signals/evaluate", {
                        dataset_id: get(d, "dataset_id"),
                        horizon_bars: num(d, "horizon"),
                      }),
                    )}
                  >
                    <Field
                      name="dataset_id"
                      title="Price history"
                      options={datasetOptions}
                    />
                    <Field
                      name="horizon"
                      title="Prediction horizon (bars)"
                      type="number"
                      min={1}
                      value={5}
                    />
                    <button className="primary" disabled={busy}>
                      Evaluate news impact
                    </button>
                  </form>
                </Panel>
              </>
            )}
            {section === "news" && (
              <>
                <Panel>
                  {" "}
                  <form
                    onSubmit={form((d) =>
                      api("signals/fetch", {
                        symbols: split(get(d, "symbols")),
                        start: get(d, "start") + "T00:00:00Z",
                        end: get(d, "end") + "T00:00:00Z",
                        method: get(d, "method"),
                      }),
                    )}
                  >
                    <Field name="symbols" title="Symbols" value="AAPL,MSFT" />
                    <Field
                      name="start"
                      title="From"
                      type="date"
                      value="2024-01-01"
                    />
                    <Field
                      name="end"
                      title="Until"
                      type="date"
                      value="2025-01-01"
                    />
                    <Field
                      name="method"
                      title="Classifier"
                      options={["baseline", "distilbert"]}
                    />
                    <button disabled={busy}>Fetch Alpaca news</button>
                  </form>
                </Panel>
              </>
            )}
            {section === "signals" && (
              <>
                <Panel>
                  <Table
                    data={signals}
                    keys={[
                      "available_at",
                      "symbols",
                      "text",
                      "score",
                      "label",
                      "model",
                      "source",
                      "fixture",
                    ]}
                  />
                </Panel>
              </>
            )}
            {section === "cash-import" && (
              <>
                <Panel subtitle="Import income and spending in one currency.">
                  <label className="file">
                    Import cash transaction CSV
                    <input
                      type="file"
                      accept=".csv"
                      onChange={(e) =>
                        void fileChange("cashflow/csv", e.target.files?.[0])
                      }
                    />
                  </label>
                  <small>
                    Columns: external_id,timestamp,amount,category,currency.
                    Income is positive, spending negative.
                  </small>
                  <button
                    onClick={() => void submit("cashflow/demo", {})}
                    disabled={busy}
                  >
                    Load synthetic cash-flow fixture
                  </button>
                  <button onClick={() => void connectSandbox()} disabled={busy}>
                    Connect Plaid Sandbox
                  </button>
                  <Table
                    data={cashbook as Record<string, Json>[]}
                    keys={["timestamp", "category", "amount", "currency"]}
                  />
                </Panel>
                <div className="tool-links">
                  <button
                    type="button"
                    onClick={() => selectSection("forecast")}
                  >
                    Forecast cash flow
                  </button>
                </div>
              </>
            )}
            {section === "forecast" && (
              <>
                <Panel subtitle="Evaluate a chronological holdout, then refit on recorded history.">
                  <form
                    onSubmit={form((d) =>
                      api("cashflow", {
                        transactions: cashbook,
                        currency: get(d, "currency"),
                        balance: num(d, "balance"),
                        days: num(d, "days"),
                        threshold: num(d, "threshold"),
                        method: get(d, "method"),
                      }),
                    )}
                  >
                    <Field
                      name="balance"
                      title="Current cash balance"
                      type="number"
                      value={10000}
                    />
                    <Field
                      name="currency"
                      title="Currency"
                      options={["CAD", "USD"]}
                    />
                    <Field
                      name="days"
                      title="Forecast horizon (days)"
                      type="number"
                      min={1}
                      max={365}
                      value={30}
                    />
                    <Field
                      name="threshold"
                      title="Alert below this balance"
                      type="number"
                      value={0}
                    />
                    <Field
                      name="method"
                      title="Forecast model"
                      options={["baseline", "prophet", "lstm"]}
                    />
                    <button
                      className="primary"
                      disabled={busy || !cashbook.length}
                    >
                      Forecast cash flow
                    </button>
                  </form>
                  <small>
                    Prophet and LSTM require the optional model dependencies and
                    at least 90 days of history.
                  </small>
                </Panel>
                <div className="tool-links">
                  <button
                    type="button"
                    onClick={() => selectSection("cash-import")}
                  >
                    Import cash flow
                  </button>
                </div>
              </>
            )}
            {section === "tax" && (
              <>
                <Panel subtitle="CAD pooled adjusted cost base across supplied taxable accounts.">
                  <form
                    className="form-grid"
                    onSubmit={form((d) =>
                      api("tax/research", {
                        portfolio_id: get(d, "portfolio_id"),
                        as_of: get(d, "as_of") + "T23:59:59Z",
                        affiliated_records_complete: d.get("complete") === "on",
                        marks_cad: Object.fromEntries(
                          get(d, "marks")
                            .split(",")
                            .filter(Boolean)
                            .map((v) => {
                              const [s, p] = v.trim().split("=");
                              return [s.toUpperCase(), Number(p)];
                            }),
                        ),
                      }),
                    )}
                  >
                    <Field
                      name="portfolio_id"
                      title="Transaction ledger"
                      options={portfolios.map((p) => ({
                        value: p.id,
                        label: p.name,
                      }))}
                    />
                    <Field
                      name="as_of"
                      title="As of date"
                      type="date"
                      value={new Date().toISOString().slice(0, 10)}
                    />
                    <Field
                      name="marks"
                      title="Current marks in CAD (for harvesting)"
                      value="AAPL=200,MSFT=500"
                      required={false}
                    />
                    <label className="check">
                      <input type="checkbox" name="complete" />
                      All own and affiliated account activity is included
                    </label>
                    <button
                      className="primary"
                      disabled={busy || !portfolios.length}
                    >
                      Research tax positions
                    </button>
                  </form>
                  <p className="muted">
                    USD trades require their transaction-date CAD exchange rate.
                    Registered accounts inform replacement checks. Unfinished
                    30-day windows and missing records stay provisional.
                  </p>
                </Panel>
                <details className="tool-advanced">
                  <summary>Tax assumptions</summary>{" "}
                  <Panel>
                    <p>
                      Include all accounts that hold identical property,
                      including affiliated and registered activity. Complex
                      overlapping disposals or affiliated ACB transfers are
                      marked for individual review.
                    </p>
                    <a
                      href="https://www.canada.ca/en/revenue-agency/services/tax/individuals/topics/about-your-tax-return/tax-return/completing-a-tax-return/personal-income/line-12700-capital-gains/capital-losses-deductions.html/1000"
                      target="_blank"
                      rel="noreferrer"
                    >
                      CRA superficial-loss guidance ↗
                    </a>
                  </Panel>
                </details>
              </>
            )}
            {section === "train" && (
              <>
                {!datasets.length && (
                  <div className="tool-empty">
                    <p>Add a price history to train a policy.</p>
                    <div className="tool-links">
                      <button onClick={() => selectSection("market-import")}>
                        {" "}
                        Import price history
                      </button>
                    </div>
                  </div>
                )}
                <Panel subtitle="The environment shares the simulator's costs and accounting.">
                  <form
                    className="form-grid"
                    onSubmit={form((d) =>
                      api("models/train", {
                        dataset_id: get(d, "dataset_id"),
                        symbols: split(get(d, "symbols")),
                        algorithm: get(d, "algorithm"),
                        timesteps: num(d, "steps"),
                        seed: num(d, "seed"),
                        capital: num(d, "capital"),
                        commission: num(d, "commission"),
                        slippage_bps: num(d, "slippage"),
                        spread_bps: num(d, "spread"),
                        participation: num(d, "participation"),
                        benchmark: get(d, "benchmark"),
                      }),
                    )}
                  >
                    <Field
                      name="dataset_id"
                      title="Training history"
                      options={datasetOptions}
                    />
                    <Field
                      name="symbols"
                      title="Policy symbols"
                      value="AAPL,MSFT"
                    />
                    <Field
                      name="algorithm"
                      title="Algorithm"
                      options={["PPO", "DDPG"]}
                    />
                    <Field
                      name="steps"
                      title="Training steps"
                      type="number"
                      min={100}
                      max={1000000}
                      value={2000}
                    />
                    <Field
                      name="seed"
                      title="Random seed"
                      type="number"
                      min={0}
                      value={42}
                    />
                    <Field
                      name="capital"
                      title="Initial USD capital"
                      type="number"
                      min={1}
                      value={100000}
                    />
                    <details className="tool-advanced">
                      <summary>Execution settings</summary>
                      <div className="form-grid">
                        <ExecutionCosts />
                      </div>
                    </details>
                    <button
                      className="primary"
                      disabled={busy || !!trainingJob || !datasets.length}
                    >
                      {trainingJob ? "Training…" : "Train and evaluate"}
                    </button>
                  </form>
                  <small>
                    Training charts update as sampled rewards arrive. Training
                    reward is not proof of predictive skill. Local CPU training
                    requires optional model dependencies. A saved checkpoint is
                    compared with buy-and-hold, SMA and momentum on held-out
                    history.
                  </small>
                </Panel>
              </>
            )}
            {section === "models" && (
              <>
                {!models.length ? (
                  <div className="tool-empty">
                    <p>Trained policies will appear here.</p>
                    <div className="tool-links">
                      <button
                        type="button"
                        onClick={() => selectSection("train")}
                      >
                        Train a policy
                      </button>
                    </div>
                  </div>
                ) : (
                  <Panel>
                    <div className="experiment-list">
                      {models.map((m) => (
                        <button key={m.id} onClick={() => setTrainingResult(m)}>
                          <Icon name="Models" />
                          <span>
                            <strong>{text(m.name)}</strong>
                            <small>
                              Seed {number(m.seed)} · test starts{" "}
                              {text(m.test_start)}
                              {m.observation_version !== 2 &&
                                " · Retrain required"}
                            </small>
                          </span>
                          <b>Inspect ↗</b>
                        </button>
                      ))}
                    </div>
                  </Panel>
                )}
              </>
            )}
            {((section === "train" && (trainingJob || trainingResult)) ||
              (section === "models" && models.length > 0)) && (
              <div ref={trainingResultsRef} style={{ scrollMarginTop: 120 }}>
                <Panel
                  title="Training and evaluation charts"
                  subtitle="Learning curves use training data; performance comparisons use untouched test history."
                >
                  {trainingJob && (
                    <>
                      <p role="status">
                        {trainingJob.message} ·{" "}
                        {(trainingJob.progress * 100).toFixed(0)}%
                      </p>
                      <TrainingCharts value={trainingJob.details} live />
                    </>
                  )}
                  {!trainingJob && (trainingResult || models.at(-1)) && (
                    <>
                      <p>
                        Saved checkpoint:{" "}
                        {text(record(trainingResult || models.at(-1)).name)} ·
                        training ends{" "}
                        {text(
                          record(trainingResult || models.at(-1)).train_end,
                        )}{" "}
                        · test starts{" "}
                        {text(
                          record(trainingResult || models.at(-1)).test_start,
                        )}
                      </p>
                      <TrainingCharts value={trainingResult || models.at(-1)} />
                    </>
                  )}
                  {!trainingJob && !trainingResult && !models.length && (
                    <p className="empty">
                      Train a policy to see learning curves and held-out
                      portfolio value against simple strategies.
                    </p>
                  )}
                </Panel>
              </div>
            )}
            {section === "documents" && (
              <>
                <Panel subtitle="Give the assistant sources it can cite by page.">
                  <label className="file">
                    Import a research PDF
                    <input
                      type="file"
                      accept=".pdf"
                      onChange={(e) =>
                        void fileChange("documents/pdf", e.target.files?.[0])
                      }
                    />
                  </label>
                  <form
                    onSubmit={form((d) =>
                      api("documents", {
                        name: get(d, "name"),
                        text: get(d, "text"),
                      }),
                    )}
                  >
                    <Field
                      name="name"
                      title="Source title"
                      value="Research notes"
                    />
                    <label className="field">
                      <span>Source text</span>
                      <textarea name="text" required />
                    </label>
                    <button disabled={busy}>Save source</button>
                  </form>
                  <div className="source-list">
                    {documents.map((d) => (
                      <div key={d.id}>
                        <span>▤</span>
                        <div>
                          <strong>{text(d.name)}</strong>
                          <small>Page {number(d.page)}</small>
                        </div>
                      </div>
                    ))}
                  </div>
                  <button
                    onClick={() => void submit("documents/reindex", {})}
                    disabled={busy || !documents.length}
                  >
                    Build local embedding index
                  </button>
                  <small>
                    Text search works before indexing. Embeddings require the
                    optional local model dependencies.
                  </small>
                </Panel>
              </>
            )}
            {section === "reports" && (
              <>
                {reports.length ? (
                  <div className="button-row">
                    {reports.map((r) => (
                      <button key={r.id} onClick={() => setResult(r.result)}>
                        {label(text(r.name))} · {r.id.slice(0, 6)}
                      </button>
                    ))}
                  </div>
                ) : (
                  <p>No saved analyses yet.</p>
                )}
              </>
            )}
            {section === "demo" && (
              <>
                <p>
                  Load a synthetic portfolio, market history, and strategies
                  into this account.
                </p>
                <div className="tool-links">
                  <button
                    className="primary"
                    disabled={busy}
                    onClick={() => void submit("demo", {})}
                  >
                    Load demo data
                  </button>
                  <button onClick={() => selectSection("holdings")}>
                    View holdings
                  </button>
                </div>
              </>
            )}
            {section &&
              !["backtest", "experiments", "train", "models"].includes(
                section,
              ) &&
              result !== null &&
              !record(result).operation && (
                <Panel title="Recorded result">
                  <Result value={result} />
                </Panel>
              )}
          </FieldChat>
        </div>
      </main>
    </div>
  );
}
