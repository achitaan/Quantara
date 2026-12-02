import { type Json, api, upload } from "@/lib/client";
import { get, split } from "./form-data";
import { Field, Panel, Table } from "./shared";
import { useWorkspace } from "./workspace-provider";

export function MarketTools() {
  const { section, datasets, busy, preferences, form, selectSection } =
    useWorkspace();
  return (
    <>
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
            <button type="button" onClick={() => selectSection("market-fetch")}>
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
              <Field name="symbols" title="Symbols" value="AAPL,MSFT,SPY" />
              <Field
                name="provider"
                title="Provider"
                options={["yahoo", "alpaca"]}
              />
              <Field name="start" title="From" type="date" value="2024-01-01" />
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
    </>
  );
}
