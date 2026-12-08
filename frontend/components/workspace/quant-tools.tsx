"use client";
import { useEffect, useState, type ReactNode } from "react";
import { SeriesChart } from "@/components/research-charts";
import { api, record, rows, type Json } from "@/lib/client";
import { label } from "@/lib/format";
import { hostOf, safeHref } from "@/lib/links";
import type { ToolId } from "@/lib/research-tools";
import { get, num, split } from "./form-data";
import { Field, Table } from "./shared";
import { useWorkspace } from "./workspace-provider";

/** The statistical tools and the free data sources, as they sit on the Tools surface. */
export const quantToolIds = [
  "covariance",
  "distribution",
  "cointegration",
  "regime",
  "monte-carlo",
  "hrp",
  "adaptive-allocation",
  "sec-filings",
  "fred-series",
  "arxiv-papers",
  "fundamentals",
] as const satisfies readonly ToolId[];
type QuantToolId = (typeof quantToolIds)[number];
export const isQuantTool = (id: string | null): id is QuantToolId =>
  quantToolIds.includes(id as QuantToolId);

type Input = {
  name: string;
  title: string;
  kind?: "dataset" | "text" | "number";
  value?: string | number;
  min?: number;
  max?: number;
  step?: number | "any";
  required?: boolean;
  list?: string;
  placeholder?: string;
};
interface Spec {
  path: string;
  button: string;
  inputs: Input[];
  build: (d: FormData) => unknown;
}

const optionalSymbols: Input = {
  name: "symbols",
  title: "Symbols (optional, comma separated)",
  required: false,
  placeholder: "All symbols in the history",
};
const symbolsOrNone = (d: FormData) => {
  const list = split(get(d, "symbols"));
  return list.length ? list : undefined;
};
const dataset: Input = {
  name: "dataset_id",
  title: "Price history",
  kind: "dataset",
};

const specs: Record<QuantToolId, Spec> = {
  covariance: {
    path: "quant/covariance",
    button: "Analyze covariance",
    inputs: [
      dataset,
      optionalSymbols,
      {
        name: "shrinkage",
        title: "Shrinkage 0 to 1 (blank to estimate)",
        kind: "number",
        min: 0,
        max: 1,
        step: "any",
        required: false,
      },
    ],
    build: (d) => ({
      dataset_id: get(d, "dataset_id"),
      symbols: symbolsOrNone(d),
      shrinkage: get(d, "shrinkage") === "" ? undefined : num(d, "shrinkage"),
    }),
  },
  distribution: {
    path: "quant/distribution",
    button: "Analyze distribution",
    inputs: [
      dataset,
      optionalSymbols,
      {
        name: "rf",
        title: "Annual risk-free rate",
        kind: "number",
        value: 0.02,
        step: "any",
      },
    ],
    build: (d) => ({
      dataset_id: get(d, "dataset_id"),
      symbols: symbolsOrNone(d),
      rf: num(d, "rf"),
    }),
  },
  cointegration: {
    path: "quant/cointegration",
    button: "Test the pair",
    inputs: [
      dataset,
      { name: "symbol_a", title: "First symbol" },
      { name: "symbol_b", title: "Second symbol" },
    ],
    build: (d) => ({
      dataset_id: get(d, "dataset_id"),
      symbol_a: get(d, "symbol_a").trim().toUpperCase(),
      symbol_b: get(d, "symbol_b").trim().toUpperCase(),
    }),
  },
  regime: {
    path: "quant/regime",
    button: "Check the regime",
    inputs: [
      dataset,
      optionalSymbols,
      {
        name: "window",
        title: "Window (days)",
        kind: "number",
        value: 20,
        min: 2,
        max: 250,
        step: 1,
      },
    ],
    build: (d) => ({
      dataset_id: get(d, "dataset_id"),
      symbols: symbolsOrNone(d),
      window: num(d, "window"),
    }),
  },
  "monte-carlo": {
    path: "quant/monte-carlo",
    button: "Run the simulation",
    inputs: [
      dataset,
      {
        name: "horizon_days",
        title: "Horizon (trading days)",
        kind: "number",
        value: 60,
        min: 1,
        max: 1260,
        step: 1,
      },
      {
        name: "paths",
        title: "Paths",
        kind: "number",
        value: 1000,
        min: 100,
        max: 20000,
        step: 100,
      },
      {
        name: "seed",
        title: "Random seed",
        kind: "number",
        value: 42,
        min: 0,
        step: 1,
      },
    ],
    build: (d) => ({
      dataset_id: get(d, "dataset_id"),
      horizon_days: num(d, "horizon_days"),
      paths: num(d, "paths"),
      seed: num(d, "seed"),
    }),
  },
  hrp: {
    path: "quant/hrp",
    button: "Compute the weights",
    inputs: [dataset, optionalSymbols],
    build: (d) => ({
      dataset_id: get(d, "dataset_id"),
      symbols: symbolsOrNone(d),
    }),
  },
  "adaptive-allocation": {
    path: "quant/adaptive-allocation",
    button: "Compare allocations",
    inputs: [
      dataset,
      optionalSymbols,
      {
        name: "condition_threshold",
        title: "Condition number limit",
        kind: "number",
        value: 50,
        min: 1,
        max: 1000000,
        step: "any",
      },
      {
        name: "min_ratio_tn",
        title: "Minimum observations per asset (T/N)",
        kind: "number",
        value: 60,
        min: 1,
        max: 5000,
        step: "any",
      },
    ],
    build: (d) => ({
      dataset_id: get(d, "dataset_id"),
      symbols: symbolsOrNone(d),
      condition_threshold: num(d, "condition_threshold"),
      min_ratio_tn: num(d, "min_ratio_tn"),
    }),
  },
  "sec-filings": {
    path: "sources/sec",
    button: "Find filings",
    inputs: [
      { name: "symbol", title: "Ticker", value: "AAPL" },
      {
        name: "forms",
        title: "Forms (optional, comma separated)",
        value: "10-K,10-Q,8-K",
        required: false,
      },
      {
        name: "limit",
        title: "How many",
        kind: "number",
        value: 8,
        min: 1,
        max: 20,
        step: 1,
      },
    ],
    build: (d) => {
      const forms = get(d, "forms")
        .toUpperCase()
        .split(/[\s,]+/)
        .filter(Boolean);
      return {
        symbol: get(d, "symbol").trim().toUpperCase(),
        forms: forms.length ? forms : undefined,
        limit: num(d, "limit"),
      };
    },
  },
  "fred-series": {
    path: "sources/fred",
    button: "Fetch the series",
    inputs: [
      {
        name: "series_id",
        title: "Series",
        value: "DGS10",
        list: "fred-series-list",
      },
      {
        name: "observations",
        title: "Observations",
        kind: "number",
        value: 12,
        min: 1,
        max: 120,
        step: 1,
      },
    ],
    build: (d) => ({
      series_id: get(d, "series_id").trim().toUpperCase(),
      observations: num(d, "observations"),
    }),
  },
  "arxiv-papers": {
    path: "sources/arxiv",
    button: "Search papers",
    inputs: [
      { name: "query", title: "Search", value: "volatility forecasting" },
      { name: "category", title: "Category", value: "q-fin" },
      {
        name: "limit",
        title: "How many",
        kind: "number",
        value: 5,
        min: 1,
        max: 10,
        step: 1,
      },
    ],
    build: (d) => ({
      query: get(d, "query").trim(),
      category: get(d, "category").trim() || "q-fin",
      limit: num(d, "limit"),
    }),
  },
  fundamentals: {
    path: "sources/fundamentals",
    button: "Look it up",
    inputs: [{ name: "symbol", title: "Ticker", value: "AAPL" }],
    build: (d) => ({ symbol: get(d, "symbol").trim().toUpperCase() }),
  },
};

/** The series the FRED form offers, from the API; a short list when it is unreachable. */
const fallbackSeries: Record<string, string> = {
  DGS10: "10-Year Treasury yield",
  DGS2: "2-Year Treasury yield",
  FEDFUNDS: "Federal funds rate",
  CPIAUCSL: "Consumer prices",
  VIXCLS: "VIX",
  UNRATE: "Unemployment rate",
};
function useFredSeries() {
  const [series, setSeries] = useState<Record<string, string>>(fallbackSeries);
  useEffect(() => {
    let live = true;
    api<{ fred?: Record<string, string> }>("sources/presets")
      .then((p) => {
        const fred = record(p).fred;
        if (live && Object.keys(record(fred)).length)
          setSeries(record(fred) as Record<string, string>);
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, []);
  return series;
}

/* ------------------------------ the result ------------------------------ */

const hidden = new Set([
  "definitions",
  "sources",
  "statistical_takeaways",
  "report_id",
  "id",
  "as_of",
  "company_name",
  "title",
]);
const isScalar = (v: unknown): v is string | number | boolean =>
  typeof v === "string" || typeof v === "number" || typeof v === "boolean";

function show(v: string | number | boolean | null | undefined) {
  if (typeof v === "boolean") return v ? "Yes" : "No";
  if (typeof v === "number")
    return Number.isInteger(v)
      ? v.toLocaleString("en")
      : v.toLocaleString("en", { maximumSignificantDigits: 4 });
  if (v === null || v === undefined || v === "") return "—";
  return String(v);
}

function Metrics({ data }: { data: Record<string, Json> }) {
  const entries = Object.entries(data).filter(
    ([k, v]) =>
      !hidden.has(k) &&
      (v === null ||
        (isScalar(v) && (typeof v !== "string" || v.length <= 48))),
  );
  if (!entries.length) return null;
  return (
    <div className="metric-strip quant-metrics">
      {entries.map(([k, v]) => (
        <div key={k}>
          <small>{label(k)}</small>
          <strong>{show(v as string | number | boolean | null)}</strong>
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

/** A nested object of plain numbers, as rows of name and value. */
function Pairs({ data }: { data: Record<string, Json> }) {
  const entries = Object.entries(data).filter(
    ([, v]) => isScalar(v) || v === null,
  );
  if (!entries.length) return null;
  return (
    <dl className="quant-pairs">
      {entries.map(([k, v]) => (
        <div key={k}>
          <dt>{label(k)}</dt>
          <dd>{show(v as string | number | boolean | null)}</dd>
        </div>
      ))}
    </dl>
  );
}

function Links({ items }: { items: Record<string, Json>[] }) {
  const links = items
    .map((s) => ({
      href: safeHref(s.url),
      title: typeof s.title === "string" && s.title ? s.title : "",
      snippet: typeof s.snippet === "string" ? s.snippet : "",
    }))
    .filter((s) => s.href);
  if (!links.length) return null;
  return (
    <Group title="Sources">
      <ul className="source-links">
        {links.map((s) => (
          <li key={s.href}>
            <a href={s.href} target="_blank" rel="noreferrer">
              {s.title || hostOf(s.href!)}
              <span aria-hidden="true"> ↗</span>
            </a>
            {s.snippet && <small>{s.snippet}</small>}
          </li>
        ))}
      </ul>
    </Group>
  );
}

function Matrix({ names, values }: { names: string[]; values: Json[][] }) {
  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            <td />
            {names.map((n) => (
              <th key={n}>{n}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {values.map((row, i) => (
            <tr key={i}>
              <th scope="row">{names[i]}</th>
              {row.map((v, j) => (
                <td key={j}>{typeof v === "number" ? v.toFixed(2) : "—"}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** One link line: a safe link when the address is plain http(s), else plain text. */
function Linked({ href, text }: { href: string | undefined; text: string }) {
  return href ? (
    <a href={href} target="_blank" rel="noreferrer">
      {text}
      <span aria-hidden="true"> ↗</span>
    </a>
  ) : (
    <strong>{text}</strong>
  );
}

/** One allocation weight as a percentage, or a dash when it was not recorded. */
const weightText = (w: Json | undefined) =>
  typeof w === "number" && Number.isFinite(w) ? (w * 100).toFixed(1) + "%" : "—";
const strings = (value: Json | undefined) =>
  Array.isArray(value)
    ? value.filter((v): v is string => typeof v === "string")
    : [];

/** HRP against Ledoit-Wolf shrunk GMV: the recommendation, why, and both weight sets. */
function AdaptiveAllocation({ data }: { data: Record<string, Json> }) {
  const method = data.recommended_method === "hrp" ? "HRP" : "Shrunk GMV";
  const recommended = record(data.recommended_weights);
  const hrp = record(data.hrp_weights);
  const gmv = record(data.shrunk_gmv_weights);
  const symbols = Array.isArray(data.symbols)
    ? data.symbols.filter((s): s is string => typeof s === "string")
    : Object.keys(recommended);
  const fig = (v: Json | undefined) =>
    typeof v === "number" ? show(v) : "—";
  const stats: [string, string][] = [
    ["Recommended", method],
    ["Condition number", fig(data.condition_number)],
    ["T/N", fig(data.t_over_n)],
    ["Observations", fig(data.observations)],
    ["Condition number limit", fig(data.condition_threshold)],
    ["Minimum T/N", fig(data.min_ratio_tn)],
    ["Shrinkage intensity", fig(data.shrinkage_intensity)],
    ["HRP volatility", weightText(data.hrp_volatility)],
    ["Shrunk GMV volatility", weightText(data.shrunk_gmv_volatility)],
  ];
  const assumptions = strings(data.assumptions);
  const limitations = strings(data.limitations);
  return (
    <>
      <div className="metric-strip quant-metrics">
        {stats.map(([name, value]) => (
          <div key={name}>
            <small>{name}</small>
            <strong>{value}</strong>
          </div>
        ))}
      </div>
      {symbols.length > 0 && (
        <Group title="Weights">
          <div
            className="table-scroll"
            role="region"
            aria-label="Allocation weights"
            tabIndex={0}
          >
            <table>
              <thead>
                <tr>
                  <th scope="col">Symbol</th>
                  <th scope="col">Recommended</th>
                  <th scope="col">HRP</th>
                  <th scope="col">Shrunk GMV</th>
                </tr>
              </thead>
              <tbody>
                {symbols.map((symbol) => (
                  <tr key={symbol}>
                    <th scope="row">{symbol}</th>
                    <td>{weightText(recommended[symbol])}</td>
                    <td>{weightText(hrp[symbol])}</td>
                    <td>{weightText(gmv[symbol])}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Group>
      )}
      {assumptions.length > 0 && (
        <Group title="Assumptions">
          <ul>
            {assumptions.map((line, i) => (
              <li key={i}>{line}</li>
            ))}
          </ul>
        </Group>
      )}
      {limitations.length > 0 && (
        <Group title="Limitations">
          <ul>
            {limitations.map((line, i) => (
              <li key={i}>{line}</li>
            ))}
          </ul>
        </Group>
      )}
    </>
  );
}

/** What a finished statistical or data-source job returned, led by its takeaways. */
export function QuantResult({
  tool,
  value,
}: {
  tool: QuantToolId;
  value: unknown;
}) {
  const obj = record(value);
  const takeaways = Array.isArray(obj.statistical_takeaways)
    ? obj.statistical_takeaways.filter(
        (t): t is string => typeof t === "string",
      )
    : [];
  const names = Array.isArray(obj.symbols)
    ? obj.symbols.filter((s): s is string => typeof s === "string")
    : [];
  const matrix = Array.isArray(obj.correlation)
    ? (obj.correlation as Json[][]).filter(Array.isArray)
    : [];
  const weights = record(obj.weights);
  const series = record(obj.series);
  const rolling = rows(obj.rolling_volatility);
  const filings = rows(obj.filings);
  const papers = rows(obj.papers);
  const fundamentals = record(obj.fundamentals);
  const compared = Boolean(obj.bootstrap && obj.normal);
  const adaptive = tool === "adaptive-allocation";
  return (
    <div className="result quant-result" data-tool={tool}>
      {takeaways.length > 0 && (
        <section className="takeaways" aria-labelledby={"takeaways-" + tool}>
          <h3 id={"takeaways-" + tool}>What stands out</h3>
          <ul>
            {takeaways.map((t, i) => (
              <li key={i}>{t}</li>
            ))}
          </ul>
        </section>
      )}
      {typeof obj.company_name === "string" && (
        <p className="quant-lead">
          <strong>{obj.company_name}</strong>
        </p>
      )}
      {typeof obj.title === "string" && (
        <p className="quant-lead">
          <strong>{obj.title}</strong>
        </p>
      )}
      {adaptive ? <AdaptiveAllocation data={obj} /> : <Metrics data={obj} />}
      {Object.keys(fundamentals).length > 0 && (
        <Group title="Fundamentals">
          <Metrics data={fundamentals} />
        </Group>
      )}
      {matrix.length > 0 && names.length === matrix.length && (
        <Group title="Correlation">
          <Matrix names={names} values={matrix} />
        </Group>
      )}
      {compared && (
        <Group title="Finishing returns by model">
          <Table
            data={Object.keys(record(obj.bootstrap)).map((k) => ({
              measure: label(k),
              bootstrap: record(obj.bootstrap)[k] ?? null,
              normal: record(obj.normal)[k] ?? null,
            }))}
            keys={["measure", "bootstrap", "normal"]}
          />
        </Group>
      )}
      {Object.keys(series).length > 0 && (
        <Group title="By symbol">
          <Table
            data={Object.entries(series).map(([symbol, stats]) => ({
              symbol,
              ...record(stats),
            }))}
            keys={[
              "symbol",
              "annualized_return",
              "annualized_volatility",
              "skewness",
              "excess_kurtosis",
              "sortino_ratio",
              "max_drawdown",
            ]}
          />
        </Group>
      )}
      {Object.keys(weights).length > 0 && tool === "hrp" && (
        <Group title="Weights">
          <Table
            data={Object.entries(weights).map(([symbol, w]) => ({
              symbol,
              weight: typeof w === "number" ? (w * 100).toFixed(1) + "%" : "—",
            }))}
            keys={["symbol", "weight"]}
          />
        </Group>
      )}
      {rolling.length > 1 && (
        <SeriesChart
          title="Rolling volatility"
          unit="%"
          series={[
            {
              name: "Annualized volatility",
              points: rolling.map((p) => ({
                x: String(p.date),
                y: typeof p.vol === "number" ? p.vol : NaN,
              })),
            },
          ]}
        />
      )}
      {["pca", "condition_number", "critical_values"].map((k) =>
        Object.keys(record(obj[k])).length ? (
          <Group key={k} title={k === "pca" ? "PCA" : label(k)}>
            <Pairs data={record(obj[k])} />
          </Group>
        ) : null,
      )}
      {filings.length > 0 && (
        <Group title="Filings">
          <ul className="source-links">
            {filings.map((f, i) => (
              <li key={i}>
                <Linked
                  href={safeHref(f.url)}
                  text={
                    [f.form, f.filing_date].filter(Boolean).join(" · ") ||
                    "Filing"
                  }
                />
                {typeof f.description === "string" && f.description && (
                  <small>{f.description}</small>
                )}
              </li>
            ))}
          </ul>
        </Group>
      )}
      {papers.length > 0 && (
        <Group title="Papers">
          <ul className="source-links">
            {papers.map((p, i) => {
              const authors = Array.isArray(p.authors)
                ? p.authors.filter((a) => typeof a === "string").join(", ")
                : "";
              return (
                <li key={i}>
                  <Linked
                    href={safeHref(p.url)}
                    text={typeof p.title === "string" ? p.title : "Paper"}
                  />
                  <small>
                    {[authors, String(p.published ?? "").slice(0, 10)]
                      .filter(Boolean)
                      .join(" · ")}
                  </small>
                  {typeof p.summary === "string" && p.summary && (
                    <small>{p.summary}</small>
                  )}
                </li>
              );
            })}
          </ul>
        </Group>
      )}
      <Links items={rows(obj.sources)} />
      <details>
        <summary>Recorded result and provenance</summary>
        <pre>{JSON.stringify(value, null, 2)}</pre>
      </details>
    </div>
  );
}

/* ------------------------------- the forms ------------------------------ */

function ToolForm({ tool }: { tool: QuantToolId }) {
  const { datasets, selectedDataset, busy, form, selectSection } =
    useWorkspace();
  const fred = useFredSeries();
  const spec = specs[tool];
  const needsDataset = spec.inputs.some((i) => i.kind === "dataset");
  const chosen = datasets.find((d) => d.id === selectedDataset) ?? datasets[0];
  const first = chosen?.symbols ?? [];
  if (needsDataset && !datasets.length)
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
  return (
    <section className="panel quant-panel">
      <form
        className="form-grid"
        onSubmit={form((d) => api(spec.path, spec.build(d)))}
      >
        {spec.inputs.map((input) => {
          if (input.kind === "dataset")
            return (
              <Field
                key={input.name}
                name={input.name}
                title={input.title}
                value={chosen?.id}
                options={datasets.map((d) => ({ value: d.id, label: d.name }))}
              />
            );
          const initial =
            tool === "cointegration" && input.name === "symbol_a"
              ? first[0]
              : tool === "cointegration" && input.name === "symbol_b"
                ? first[1]
                : input.value;
          return (
            <label className="field" key={input.name}>
              <span>{input.title}</span>
              <input
                name={input.name}
                type={input.kind === "number" ? "number" : "text"}
                defaultValue={initial}
                min={input.min}
                max={input.max}
                step={input.step}
                required={input.required ?? true}
                list={input.list}
                placeholder={input.placeholder}
                autoComplete="off"
                spellCheck={false}
              />
              {input.list === "fred-series-list" && (
                <datalist id="fred-series-list">
                  {Object.entries(fred).map(([id, name]) => (
                    <option key={id} value={id}>
                      {name}
                    </option>
                  ))}
                </datalist>
              )}
            </label>
          );
        })}
        <button className="primary" disabled={busy}>
          {spec.button}
        </button>
      </form>
      <p className="muted">
        Research only. Calculations run in Python on your recorded data.
      </p>
    </section>
  );
}

/** Forms for the statistical tools and the free data sources. */
export function QuantTools() {
  const { section, result } = useWorkspace();
  if (!isQuantTool(section)) return null;
  const done = result !== null && !record(result).operation;
  return (
    <>
      <ToolForm key={section} tool={section} />
      {done && (
        <section className="panel quant-panel" aria-label="Result">
          <QuantResult tool={section} value={result} />
        </section>
      )}
    </>
  );
}
