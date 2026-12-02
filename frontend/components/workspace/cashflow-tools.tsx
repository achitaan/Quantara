import { type Json, api } from "@/lib/client";
import { get, num } from "./form-data";
import { Field, Panel, Table } from "./shared";
import { useWorkspace } from "./workspace-provider";

export function CashflowTools() {
  const {
    section,
    cashbook,
    busy,
    submit,
    form,
    fileChange,
    connectSandbox,
    selectSection,
  } = useWorkspace();
  return (
    <>
      {section === "cash-import" && (
        <>
          <Panel subtitle="Import income and spending in one currency.">
            <label className="file">
              Import cash transaction CSV
              <input
                type="file"
                accept=".csv"
                onChange={(e) =>
                  void fileChange("cashflow/csv", e.target.files?.[0])
                }
              />
            </label>
            <small>
              Columns: external_id,timestamp,amount,category,currency. Income is
              positive, spending negative.
            </small>
            <button
              onClick={() => void submit("cashflow/demo", {})}
              disabled={busy}
            >
              Load synthetic cash-flow fixture
            </button>
            <button onClick={() => void connectSandbox()} disabled={busy}>
              Connect Plaid Sandbox
            </button>
            <Table
              data={cashbook as Record<string, Json>[]}
              keys={["timestamp", "category", "amount", "currency"]}
            />
          </Panel>
          <div className="tool-links">
            <button type="button" onClick={() => selectSection("forecast")}>
              Forecast cash flow
            </button>
          </div>
        </>
      )}
      {section === "forecast" && (
        <>
          <Panel subtitle="Evaluate a chronological holdout, then refit on recorded history.">
            <form
              onSubmit={form((d) =>
                api("cashflow", {
                  transactions: cashbook,
                  currency: get(d, "currency"),
                  balance: num(d, "balance"),
                  days: num(d, "days"),
                  threshold: num(d, "threshold"),
                  method: get(d, "method"),
                }),
              )}
            >
              <Field
                name="balance"
                title="Current cash balance"
                type="number"
                value={10000}
              />
              <Field
                name="currency"
                title="Currency"
                options={["CAD", "USD"]}
              />
              <Field
                name="days"
                title="Forecast horizon (days)"
                type="number"
                min={1}
                max={365}
                value={30}
              />
              <Field
                name="threshold"
                title="Alert below this balance"
                type="number"
                value={0}
              />
              <Field
                name="method"
                title="Forecast model"
                options={["baseline", "prophet", "lstm"]}
              />
              <button className="primary" disabled={busy || !cashbook.length}>
                Forecast cash flow
              </button>
            </form>
            <small>
              Prophet and LSTM require the optional model dependencies and at
              least 90 days of history.
            </small>
          </Panel>
          <div className="tool-links">
            <button type="button" onClick={() => selectSection("cash-import")}>
              Import cash flow
            </button>
          </div>
        </>
      )}
    </>
  );
}
