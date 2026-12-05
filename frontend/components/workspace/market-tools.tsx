import { useState } from "react";
import { type Json, api, upload } from "@/lib/client";
import { get, split } from "./form-data";
import { Field, Panel, Table } from "./shared";
import { useWorkspace } from "./workspace-provider";

const isoDay = (date: Date) => date.toISOString().slice(0, 10);

/** Quick-fill symbol sets for the fetch form. */
const symbolPresets = [
  { name: "Multi-asset ETFs (8)", symbols: "SPY,QQQ,IWM,EFA,TLT,IEF,GLD,DBC" },
  { name: "US Mega-Cap + SPY", symbols: "AAPL,MSFT,NVDA,AMZN,GOOGL,SPY" },
] as const;

/**
 * Live history fetch. The window defaults to the last three years ending today
 * (UTC), so a fresh Yahoo dataset is current and holds more than 252 daily
 * bars, enough for the 12-1 momentum and time-series momentum strategies.
 */
function MarketFetch() {
  const { busy, form, selectSection } = useWorkspace();
  const [symbols, setSymbols] = useState("AAPL,MSFT,SPY");
  const [{ start, end }] = useState(() => {
    const now = new Date();
    return {
      end: isoDay(now),
      start: isoDay(
        new Date(
          Date.UTC(now.getUTCFullYear() - 3, now.getUTCMonth(), now.getUTCDate()),
        ),
      ),
    };
  });
  return (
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
          <label className="field">
            <span>Symbols</span>
            <input
              name="symbols"
              value={symbols}
              onChange={(e) => setSymbols(e.target.value)}
              required
            />
          </label>
          <div className="bot-links" role="group" aria-label="Symbol presets">
            {symbolPresets.map((preset) => (
              <button
                key={preset.name}
                type="button"
                onClick={() => setSymbols(preset.symbols)}
              >
                {preset.name}
              </button>
            ))}
          </div>
          <Field
            name="provider"
            title="Provider"
            options={["yahoo", "alpaca"]}
          />
          <Field name="start" title="From" type="date" value={start} />
          <Field
            name="end"
            title="Until (exclusive)"
            type="date"
            value={end}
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
          Yahoo intraday coverage is limited. Alpaca needs backend credentials
          and uses IEX coverage.
        </small>
      </Panel>
      <div className="tool-links">
        <button type="button" onClick={() => selectSection("market-library")}>
          Browse saved datasets
        </button>
      </div>
    </>
  );
}

export function MarketTools() {
  const { section, datasets, busy, preferences, form, selectSection } =
    useWorkspace();
  return (
    <>
      {section === "watchlist" && (
        <>
          <Panel>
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
          <Panel>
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
      {section === "market-fetch" && <MarketFetch />}
      {section === "market-import" && (
        <>
          <Panel>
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
