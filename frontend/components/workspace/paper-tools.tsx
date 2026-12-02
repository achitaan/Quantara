import { api, record } from "@/lib/client";
import { money, number, text, label } from "@/lib/format";
import { get, num } from "./form-data";
import { Field, Panel, ExecutionCosts } from "./shared";
import { useWorkspace } from "./workspace-provider";

export function PaperTools() {
  const {
    section,
    datasets,
    strategies,
    papers,
    setResult,
    busy,
    submit,
    form,
    selectSection,
    datasetOptions,
    strategyOptions,
  } = useWorkspace();
  return (
    <>
      {section === "paper-create" && (
        <>
          {(!datasets.length || !strategies.length) && (
            <div className="tool-empty">
              <p>A virtual account needs a price history and a strategy.</p>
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
              <Field name="mode" title="Mode" options={["replay", "forward"]} />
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
              Forward mode requires raw provider history. In native development,
              use Poll arriving bars. Docker's worker polls running accounts
              every minute.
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
                subtitle={label(text(p.mode)) + " · " + label(text(p.status))}
              >
                <div className="balance">
                  <small>Cash remaining</small>
                  <strong>{money(number(record(p.state).cash))}</strong>
                </div>
                {p.stale && (
                  <p className="notice">
                    Feed is stale. Review the most recent provider timestamp.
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
                          void submit("paper-accounts/" + p.id + "/control", {
                            action,
                          })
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
                  <button onClick={() => setResult(p)}>Inspect orders</button>
                </div>
              </Panel>
            ))}
          </div>
          <div className="tool-links">
            <button type="button" onClick={() => selectSection("paper-create")}>
              Create a paper account
            </button>
          </div>
        </>
      )}
    </>
  );
}
