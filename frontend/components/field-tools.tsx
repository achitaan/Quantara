"use client";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/client";
import type { components } from "@/lib/api-types";
type Memory = components["schemas"]["SavedPreference"];
type Watch = components["schemas"]["SavedWatch"];
/** A recorded UTC time as its date (YYYY-MM-DD), or "" when absent or unreadable. */
const day = (value: string | null | undefined) => {
  const time = value ? Date.parse(value) : NaN;
  return Number.isFinite(time) ? new Date(time).toISOString().slice(0, 10) : "";
};
export function FieldTools({
  mode,
  preset = {},
}: {
  mode: "Memory" | "Market watches";
  preset?: Partial<Pick<Watch, "symbol" | "direction" | "percent">>;
}) {
  const [memories, setMemories] = useState<Memory[]>([]),
    [watches, setWatches] = useState<Watch[]>([]);
  const [name, setName] = useState(""),
    [value, setValue] = useState("");
  const [symbol, setSymbol] = useState(preset.symbol ?? ""),
    [percent, setPercent] = useState(String(preset.percent ?? 3)),
    [direction, setDirection] = useState<"above" | "below">(
      preset.direction ?? "below",
    ),
    [editing, setEditing] = useState("");
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [showHistory, setShowHistory] = useState(false),
    [notice, setNotice] = useState("");
  const load = useCallback(async () => {
    if (mode === "Memory")
      setMemories(
        await api<Memory[]>(
          showHistory
            ? "companion/memory?include_history=true"
            : "companion/memory",
        ),
      );
    else setWatches(await api<Watch[]>("companion/watches"));
  }, [mode, showHistory]);
  useEffect(() => {
    void load().catch((e) => setError(e.message));
  }, [load]);
  async function change(operation: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await operation();
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save the change.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="field-tools">
      {error && <p role="alert">{error}</p>}
      {mode === "Memory" ? (
        <>
          <label className="memory-history">
            <input
              type="checkbox"
              checked={showHistory}
              onChange={(e) => {
                setNotice("");
                setShowHistory(e.target.checked);
              }}
            />
            <span>Show history</span>
          </label>
          {notice && (
            <p className="memory-notice" role="status">
              {notice}
            </p>
          )}
          {memories.map((m) => {
            const superseded = Boolean(m.invalid_at);
            const since = day(m.valid_from);
            const until = day(m.invalid_at);
            return (
              <div
                className={"field-item" + (superseded ? " superseded" : "")}
                key={m.id}
              >
                <span>
                  <strong>{m.name}</strong> {m.value}
                  {showHistory && (
                    <>
                      {" "}
                      <small className="memory-status">
                        {superseded ? "Superseded" : "Active"}
                      </small>
                      {(since || until) && (
                        <small className="memory-dates">
                          {superseded
                            ? [since && "From " + since, until && "replaced " + until]
                                .filter(Boolean)
                                .join(", ")
                            : "Since " + since}
                        </small>
                      )}
                    </>
                  )}
                </span>
                {!superseded && (
                  <button
                    onClick={() => {
                      setName(m.name);
                      setValue(m.value);
                    }}
                  >
                    Edit
                  </button>
                )}
                {!superseded && (
                  <button
                    disabled={busy}
                    onClick={() =>
                      void change(() =>
                        api("companion/memory/" + m.id, undefined, "DELETE"),
                      )
                    }
                  >
                    Forget
                  </button>
                )}
                <button
                  disabled={busy}
                  onClick={() =>
                    void change(async () => {
                      await api(
                        "companion/memory/" + m.id + "/erase",
                        undefined,
                        "POST",
                      );
                      setNotice("Erased preference and all earlier versions.");
                    })
                  }
                >
                  Erase all
                </button>
              </div>
            );
          })}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void change(async () => {
                await api("companion/memory", { name, value }, "PUT");
                setName("");
                setValue("");
              });
            }}
          >
            <label>
              Preference
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                required
                maxLength={80}
                placeholder="Reporting currency"
              />
            </label>
            <label>
              Value
              <input
                value={value}
                onChange={(e) => setValue(e.target.value)}
                required
                maxLength={500}
                placeholder="CAD"
              />
            </label>
            <button className="primary" disabled={busy}>
              Save preference
            </button>
          </form>
          <a href="/api/companion/memory" download="quantara-memory.json">
            Export preferences
          </a>
        </>
      ) : (
        <>
          {watches.map((w) => (
            <div className="field-item" key={w.id}>
              <span>
                <strong>{w.symbol}</strong> {w.direction} {w.percent}% ·{" "}
                {w.status}
                {w.observed_at && (
                  <small>
                    Observed {new Date(w.observed_at).toLocaleString()}
                  </small>
                )}
              </span>
              <button
                onClick={() => {
                  setEditing(w.id);
                  setSymbol(w.symbol);
                  setDirection(w.direction);
                  setPercent(String(w.percent));
                }}
              >
                Edit
              </button>
              <button
                disabled={busy}
                onClick={() =>
                  void change(() =>
                    api(
                      "companion/watches/" + w.id,
                      {
                        symbol: w.symbol,
                        direction: w.direction,
                        percent: w.percent,
                        enabled: !w.enabled,
                      },
                      "PUT",
                    ),
                  )
                }
              >
                {w.enabled ? "Pause" : "Resume"}
              </button>
            </div>
          ))}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void change(async () => {
                await api(
                  "companion/watches" + (editing ? "/" + editing : ""),
                  {
                    symbol: symbol.trim().toUpperCase(),
                    direction,
                    percent: Number(percent),
                    enabled: true,
                  },
                  editing ? "PUT" : "POST",
                );
                setEditing("");
                setSymbol("");
              });
            }}
          >
            <label>
              Symbol
              <input
                value={symbol}
                onChange={(e) => setSymbol(e.target.value.toUpperCase())}
                maxLength={15}
                placeholder="AMD"
                required
              />
            </label>
            <label>
              Trigger
              <select
                value={direction}
                onChange={(e) =>
                  setDirection(e.target.value as typeof direction)
                }
              >
                <option value="below">Below previous close</option>
                <option value="above">Above previous close</option>
              </select>
            </label>
            <label>
              Move (%)
              <input
                type="number"
                step=".01"
                min=".01"
                max="100"
                value={percent}
                onChange={(e) => setPercent(e.target.value)}
                required
              />
            </label>
            <button className="primary" disabled={busy}>
              {editing ? "Save changes" : "Create watch"}
            </button>
          </form>
        </>
      )}
    </section>
  );
}
