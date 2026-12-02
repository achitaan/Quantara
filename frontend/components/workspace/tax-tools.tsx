import { api } from "@/lib/client";
import { get } from "./form-data";
import { Field, Panel } from "./shared";
import { useWorkspace } from "./workspace-provider";

export function TaxTools() {
  const { section, portfolios, busy, form } = useWorkspace();
  return (
    <>
      {section === "tax" && (
        <>
          <Panel subtitle="CAD pooled adjusted cost base across supplied taxable accounts.">
            <form
              className="form-grid"
              onSubmit={form((d) =>
                api("tax/research", {
                  portfolio_id: get(d, "portfolio_id"),
                  as_of: get(d, "as_of") + "T23:59:59Z",
                  affiliated_records_complete: d.get("complete") === "on",
                  marks_cad: Object.fromEntries(
                    get(d, "marks")
                      .split(",")
                      .filter(Boolean)
                      .map((v) => {
                        const [s, p] = v.trim().split("=");
                        return [s.toUpperCase(), Number(p)];
                      }),
                  ),
                }),
              )}
            >
              <Field
                name="portfolio_id"
                title="Transaction ledger"
                options={portfolios.map((p) => ({
                  value: p.id,
                  label: p.name,
                }))}
              />
              <Field
                name="as_of"
                title="As of date"
                type="date"
                value={new Date().toISOString().slice(0, 10)}
              />
              <Field
                name="marks"
                title="Current marks in CAD (for harvesting)"
                value="AAPL=200,MSFT=500"
                required={false}
              />
              <label className="check">
                <input type="checkbox" name="complete" />
                All own and affiliated account activity is included
              </label>
              <button className="primary" disabled={busy || !portfolios.length}>
                Research tax positions
              </button>
            </form>
            <p className="muted">
              USD trades require their transaction-date CAD exchange rate.
              Registered accounts inform replacement checks. Unfinished 30-day
              windows and missing records stay provisional.
            </p>
          </Panel>
          <details className="tool-advanced">
            <summary>Tax assumptions</summary>{" "}
            <Panel>
              <p>
                Include all accounts that hold identical property, including
                affiliated and registered activity. Complex overlapping
                disposals or affiliated ACB transfers are marked for individual
                review.
              </p>
              <a
                href="https://www.canada.ca/en/revenue-agency/services/tax/individuals/topics/about-your-tax-return/tax-return/completing-a-tax-return/personal-income/line-12700-capital-gains/capital-losses-deductions.html/1000"
                target="_blank"
                rel="noreferrer"
              >
                CRA superficial-loss guidance ↗
              </a>
            </Panel>
          </details>
        </>
      )}
    </>
  );
}
