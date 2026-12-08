import { api, record, rows } from "@/lib/client";
import { number, text } from "@/lib/format";
import { get, num } from "./form-data";
import { Chart, Result } from "./result";
import { Field, Panel, ExecutionCosts, Icon } from "./shared";
import { useWorkspace } from "./workspace-provider";

export function SimulationTools() {
  const {
    section,
    datasets,
    strategies,
    backtests,
    error,
    busy,
    simulationResult,
    setSimulationResult,
    simulationResultsRef,
    form,
    selectSection,
    datasetOptions,
    strategyOptions,
    active,
    backtestJob,
    lastTest,
  } = useWorkspace();
  return (
    <>
      {section === "backtest" && (
        <>
          {(!datasets.length || !strategies.length) && (
            <div className="tool-empty">
              <p>Choose a price history and a strategy to run a backtest.</p>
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
                <button type="button" onClick={() => selectSection("demo")}>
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
                  impact_model:
                    get(d, "impact_model") === "almgren" ? "almgren" : "fixed",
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
                  <Field
                    name="impact_model"
                    title="Impact model"
                    value="fixed"
                    options={[
                      { value: "fixed", label: "Fixed bps" },
                      { value: "almgren", label: "Almgren (2005) nonlinear" },
                    ]}
                  />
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
                <button type="button" onClick={() => selectSection("backtest")}>
                  Run a backtest
                </button>
              </div>
            </div>
          ) : (
            <Panel>
              <div className="experiment-list">
                {[...backtests].reverse().map((b) => (
                  <button key={b.id} onClick={() => setSimulationResult(b)}>
                    <Icon name="Simulator" />
                    <span>
                      <strong>{text(b.name)}</strong>
                      <small>
                        {b.fixture ? "Synthetic fixture" : text(b.source)} ·{" "}
                        {text(b.evaluation)}
                        {b.engine_version !== 2 && " · Rerun required"}
                      </small>
                    </span>
                    <b>
                      {(number(record(b.metrics).total_return) * 100).toFixed(
                        2,
                      )}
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
          <Panel title="Simulation results">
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
                      {saved.fixture ? "Synthetic fixture" : text(saved.source)}
                    </p>
                    <p>
                      {text(record(saved.period).start).slice(0, 10)} →{" "}
                      {text(record(saved.period).end).slice(0, 10)}
                    </p>
                    <p>
                      Benchmark return:{" "}
                      {(
                        number(record(saved.benchmark_metrics).total_return) *
                        100
                      ).toFixed(2)}
                      %. {text(record(saved.benchmark_comparison).scope)}
                    </p>
                    <Result value={saved} />
                    <a
                      href={"/api/backtests/" + text(saved.id) + "/trades.csv"}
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
    </>
  );
}
