import ReactMarkdown from "react-markdown";
import { EquityCharts, SeriesChart } from "@/components/research-charts";
import { record, rows, type Json } from "@/lib/client";
import { label, number, text } from "@/lib/format";
import { Table } from "./shared";

export function Chart({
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
export function Result({ value }: { value: unknown }) {
  const obj = record(value);
  const metrics = record(obj.metrics ?? obj.risk ?? obj.evaluation ?? obj);
  const state = record(obj.state);
  const modelEvaluation = record(obj.model_evaluation);
  const changedCosts = modelEvaluation.cost_settings_changed;
  return (
    <div className="result">
      {Array.isArray(obj.statistical_takeaways) &&
        obj.statistical_takeaways.length > 0 && (
          <section className="takeaways">
            <h3>What stands out</h3>
            <ul>
              {obj.statistical_takeaways
                .filter((t): t is string => typeof t === "string")
                .map((t, i) => (
                  <li key={i}>{t}</li>
                ))}
            </ul>
          </section>
        )}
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
          Provisional: records or replacement windows are incomplete.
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
