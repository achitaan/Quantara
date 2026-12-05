import { type Json, api } from "@/lib/client";
import { text } from "@/lib/format";
import { get, num, split } from "./form-data";
import { methods } from "./sections";
import { Field, Panel, Table } from "./shared";
import { useWorkspace } from "./workspace-provider";

/** Optimize rejects "hrp", so only the strategy form offers it on top of the shared list. */
const rebalanceMethods = [
  ...methods.filter((m) => m !== "black_litterman"),
  "hrp",
];

/**
 * Optional quant fields, sent only for the templates that read them, so older
 * templates keep posting exactly what they did before.
 */
function strategyExtras(d: FormData): Record<string, boolean | number> {
  const type = get(d, "type");
  const extras: Record<string, boolean | number> = {};
  if (type === "momentum_12_1" && d.get("absolute_filter") !== null)
    extras.absolute_filter = true;
  const topK = get(d, "top_k");
  if (
    topK &&
    ["momentum_12_1", "reversal_5d", "random_control"].includes(type) &&
    Number.isInteger(Number(topK))
  )
    extras.top_k = Number(topK);
  const vol = num(d, "target_vol");
  if (type === "tsmom" && Number.isFinite(vol) && vol > 0)
    extras.target_vol = vol / 100;
  const seed = num(d, "seed");
  if (type === "random_control" && Number.isInteger(seed))
    extras.seed = seed;
  return extras;
}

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
          <Panel>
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
                  ...strategyExtras(d),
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
                  "momentum_12_1",
                  "tsmom",
                  "reversal_5d",
                  "random_control",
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
                options={rebalanceMethods}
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
              <label className="bot-check">
                <input type="checkbox" name="absolute_filter" />
                <span>Absolute momentum cash filter (12-1)</span>
              </label>
              <Field
                name="top_k"
                title="Top K symbols"
                type="number"
                min={1}
                max={30}
                step={1}
                required={false}
              />
              <Field
                name="target_vol"
                title="Target volatility (% / yr)"
                type="number"
                min={0.1}
                max={200}
                step="any"
                value={12}
              />
              <Field
                name="seed"
                title="Random seed"
                type="number"
                min={0}
                max={2147483647}
                step={1}
                value={42}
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
