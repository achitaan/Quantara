import { TrainingCharts } from "@/components/research-charts";
import { api, record } from "@/lib/client";
import { number, text } from "@/lib/format";
import { get, num, split } from "./form-data";
import { Field, Panel, ExecutionCosts, Icon } from "./shared";
import { useWorkspace } from "./workspace-provider";

export function ModelTools() {
  const {
    section,
    datasets,
    models,
    busy,
    trainingResult,
    setTrainingResult,
    trainingResultsRef,
    form,
    selectSection,
    datasetOptions,
    trainingJob,
  } = useWorkspace();
  return (
    <>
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
              <Field name="symbols" title="Policy symbols" value="AAPL,MSFT" />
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
              Training charts update as sampled rewards arrive. Training reward
              is not proof of predictive skill. Local CPU training requires
              optional model dependencies. A saved checkpoint is compared with
              buy-and-hold, SMA and momentum on held-out history.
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
                <button type="button" onClick={() => selectSection("train")}>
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
                        Seed {number(m.seed)} · test starts {text(m.test_start)}
                        {m.observation_version !== 2 && " · Retrain required"}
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
                  {text(record(trainingResult || models.at(-1)).train_end)} ·
                  test starts{" "}
                  {text(record(trainingResult || models.at(-1)).test_start)}
                </p>
                <TrainingCharts value={trainingResult || models.at(-1)} />
              </>
            )}
            {!trainingJob && !trainingResult && !models.length && (
              <p className="empty">
                Train a policy to see learning curves and held-out portfolio
                value against simple strategies.
              </p>
            )}
          </Panel>
        </div>
      )}
    </>
  );
}
