import { api } from "@/lib/client";
import { get, num, split } from "./form-data";
import { Field, Panel, Table } from "./shared";
import { useWorkspace } from "./workspace-provider";

export function SignalTools() {
  const {
    section,
    signals,
    busy,
    form,
    fileChange,
    selectSection,
    datasetOptions,
  } = useWorkspace();
  return (
    <>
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
            <button type="button" onClick={() => selectSection("signals")}>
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
              <Field name="start" title="From" type="date" value="2024-01-01" />
              <Field name="end" title="Until" type="date" value="2025-01-01" />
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
    </>
  );
}
