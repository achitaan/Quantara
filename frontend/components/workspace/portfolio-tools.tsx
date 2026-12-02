import { Holdings } from "@/components/current-overview";
import { type Json, api } from "@/lib/client";
import { get, num } from "./form-data";
import { methods } from "./sections";
import { Field, Panel, Table } from "./shared";
import { useWorkspace } from "./workspace-provider";

export function PortfolioTools() {
  const {
    section,
    portfolios,
    busy,
    selectedPortfolio,
    selectedDataset,
    allocationMode,
    setAllocationMode,
    form,
    fileChange,
    changeContext,
    selectSection,
    portfolio,
    dataset,
    datasetOptions,
    equalWeights,
  } = useWorkspace();
  return (
    <>
      {section === "holdings" && (
        <>
          <Holdings
            portfolios={portfolios}
            portfolio={portfolio}
            onSelect={(id) => void changeContext("portfolio_id", id)}
            open={selectSection}
          />
        </>
      )}
      {section === "portfolio-create" && (
        <>
          <Panel subtitle="Start with a cash deposit, then import your transactions.">
            <form
              onSubmit={form((d) =>
                api("portfolios", {
                  name: get(d, "name"),
                  currency: get(d, "currency"),
                  transactions: [
                    {
                      external_id: crypto.randomUUID(),
                      timestamp: new Date().toISOString(),
                      type: "deposit",
                      amount: num(d, "capital"),
                      currency: get(d, "currency"),
                    },
                  ],
                }),
              )}
            >
              <Field
                name="name"
                title="Portfolio name"
                value="My research portfolio"
              />
              <Field
                name="currency"
                title="Account currency"
                value="USD"
                options={["USD", "CAD"]}
              />
              <Field
                name="capital"
                title="Initial cash"
                type="number"
                min={1}
                value={100000}
              />
              <button className="primary" disabled={busy}>
                Create portfolio
              </button>
            </form>
          </Panel>
        </>
      )}
      {section === "ledger" && (
        <>
          {portfolio ? (
            <>
              {" "}
              <label className="field">
                <span>Active portfolio</span>
                <select
                  value={selectedPortfolio}
                  onChange={(e) =>
                    void changeContext("portfolio_id", e.target.value)
                  }
                >
                  {portfolios.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </label>{" "}
              <label className="file">
                Import transaction CSV
                <input
                  type="file"
                  accept=".csv"
                  onChange={(e) =>
                    void fileChange(
                      "portfolios/" + portfolio.id + "/csv",
                      e.target.files?.[0],
                    )
                  }
                />
              </label>
              <small>
                Columns: external_id, timestamp (with timezone), type, symbol,
                quantity, price, amount, fee, currency, fx_cad, account,
                account_type, affiliated.
              </small>{" "}
              {portfolio && (
                <Panel title="Transaction ledger">
                  <Table
                    data={
                      portfolio.transactions as unknown as Record<
                        string,
                        Json
                      >[]
                    }
                    keys={[
                      "timestamp",
                      "type",
                      "symbol",
                      "quantity",
                      "price",
                      "amount",
                      "fee",
                      "fx_cad",
                    ]}
                  />
                </Panel>
              )}
            </>
          ) : (
            <div className="tool-empty">
              <p>Create a portfolio before importing transactions.</p>
              <div className="tool-links">
                <button
                  type="button"
                  onClick={() => selectSection("portfolio-create")}
                >
                  Create a portfolio
                </button>
              </div>
            </div>
          )}
        </>
      )}
      {section === "risk" && (
        <>
          {!dataset && (
            <div className="tool-empty">
              <p>Add price history to run an analysis.</p>
              <div className="tool-links">
                <button onClick={() => selectSection("market-import")}>
                  {" "}
                  Import price history
                </button>
              </div>
            </div>
          )}
          <Panel subtitle="Equal-weight risk research and allocation proposals from selected market history.">
            <form
              className="form-grid"
              onSubmit={form((d) =>
                api(
                  get(d, "analysis") === "risk"
                    ? "risk"
                    : "portfolios/optimize",
                  get(d, "analysis") === "risk"
                    ? {
                        dataset_id: selectedDataset,
                        weights: equalWeights,
                      }
                    : {
                        dataset_id: selectedDataset,
                        method: get(d, "method"),
                        holdings: equalWeights,
                        max_weight: num(d, "cap"),
                        views: Object.fromEntries(
                          get(d, "views")
                            .split(",")
                            .filter(Boolean)
                            .map((v) => {
                              const [s, w] = v.trim().split("=");
                              return [s.toUpperCase(), Number(w)];
                            }),
                        ),
                      },
                ),
              )}
            >
              <label className="field">
                <span>Market history</span>
                <select
                  value={selectedDataset}
                  onChange={(e) =>
                    void changeContext("dataset_id", e.target.value)
                  }
                >
                  {datasetOptions.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span>Analysis</span>
                <select
                  name="analysis"
                  value={allocationMode ? "optimize" : "risk"}
                  onChange={(event) =>
                    setAllocationMode(event.target.value === "optimize")
                  }
                >
                  <option value="risk">Portfolio risk</option>
                  <option value="optimize">Optimize allocation</option>
                </select>
              </label>
              {allocationMode && (
                <>
                  <Field
                    name="method"
                    title="Allocation method"
                    options={methods}
                  />
                  <Field
                    name="cap"
                    title="Maximum asset weight"
                    type="number"
                    min={0.01}
                    max={1}
                    step={0.01}
                    value={1}
                  />
                  <Field
                    name="views"
                    title="Annual return views (Black–Litterman)"
                    value=""
                    required={false}
                  />
                </>
              )}
              <button className="primary" disabled={busy || !dataset}>
                Run analysis
              </button>
            </form>
            <small>
              Risk uses equal weights over recorded holdings (or dataset symbols
              when no holdings exist).{" "}
              {allocationMode && "Return views use AAPL=0.08,MSFT=0.06."}
            </small>
          </Panel>
        </>
      )}
    </>
  );
}
