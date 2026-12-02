import { type Json, api } from "@/lib/client";
import { text } from "@/lib/format";
import { get, num, split } from "./form-data";
import { methods } from "./sections";
import { Field, Panel, Table } from "./shared";
import { useWorkspace } from "./workspace-provider";

export function StrategyTools() {
  const { section, strategies, models, busy, form, selectSection } =
    useWorkspace();
  return (
    <>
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
    </>
  );
}
