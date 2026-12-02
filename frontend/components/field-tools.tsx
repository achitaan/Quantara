"use client";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/client";
import type { components } from "@/lib/api-types";
type Memory = components["schemas"]["SavedPreference"];
type Watch = components["schemas"]["SavedWatch"];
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
  const load = useCallback(async () => {
    if (mode === "Memory") setMemories(await api<Memory[]>("companion/memory"));
    else setWatches(await api<Watch[]>("companion/watches"));
  }, [mode]);
  useEffect(() => {
    void load().catch((e) => setError(e.message));
  }, [load]);
  async function change(operation: () => Promise<unknown>) {
    setBusy(true);
    setError("");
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
          <p>Save a preference the marmot should use in future research.</p>
          {memories.map((m) => (
            <div className="field-item" key={m.id}>
              <span>
                <strong>{m.name}</strong> {m.value}
              </span>
              <button
                onClick={() => {
                  setName(m.name);
                  setValue(m.value);
                }}
              >
                Edit
              </button>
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
            </div>
          ))}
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
          <p>
            Watch a move from the previous close. Alerts and the closing brief
            arrive here.
          </p>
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
