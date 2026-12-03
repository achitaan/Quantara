"use client";
import { CurrentHero, RecordedHoldings } from "@/components/current-overview";
import { SeriesChart } from "@/components/research-charts";
import { MarmotAvatar } from "@/components/marmot-avatar";
import { record, rows } from "@/lib/client";
import { number, text } from "@/lib/format";
import { useSurfaceFocus } from "./use-surface-focus";
import { useWorkspace } from "./workspace-provider";

/** Holdings, recorded cash and the latest simulation, as before the redesign. */
export function PortfolioSurface() {
  const {
    portfolios,
    preferences,
    changeContext,
    openTool,
    portfolio,
    lastTest,
  } = useWorkspace();
  const title = useSurfaceFocus<HTMLHeadingElement>();
  const holdings = Object.keys(portfolio?.balance.holdings || {});
  const transactions = portfolio?.transactions || [];
  return (
    <>
      <CurrentHero
        portfolios={portfolios}
        portfolio={portfolio}
        titleRef={title}
        onSelect={(id) => void changeContext("portfolio_id", id)}
      />
      <div className="content current-content current-overview-content">
        <section className="current-overview" aria-label="Portfolio overview">
          <div className="current-section-bar">
            <h2 className="section-title">Holdings</h2>
          </div>
          <div className="current-dashboard">
            <div className="current-holdings">
              {portfolio && holdings.length ? (
                <RecordedHoldings portfolio={portfolio} />
              ) : (
                <div className="current-empty">
                  <MarmotAvatar size="lg" />
                  <h2>{portfolio ? "No holdings yet" : "No portfolio yet"}</h2>
                </div>
              )}
              <div className="current-holdings-actions">
                <button
                  type="button"
                  className="text-action"
                  onClick={() =>
                    openTool(portfolio ? "ledger" : "portfolio-create")
                  }
                >
                  <span aria-hidden="true">＋</span>
                  {portfolio ? "Add / import holdings" : "Create portfolio"}
                </button>
                <button
                  type="button"
                  className="text-action"
                  onClick={() => openTool("risk")}
                >
                  <span aria-hidden="true">⇄</span>Risk & allocation
                </button>
                {holdings.length > 0 && (
                  <span>
                    {holdings.length}{" "}
                    {holdings.length === 1 ? "security" : "securities"}
                  </span>
                )}
              </div>
            </div>
            <aside
              className="current-simulation"
              aria-labelledby="current-simulation-title"
            >
              <div className="current-panel-title">
                <h2 id="current-simulation-title">Simulation</h2>
                <button
                  type="button"
                  className="icon-action"
                  aria-label="Open simulator"
                  onClick={() => openTool("backtest")}
                >
                  ↗
                </button>
              </div>
              <p className="current-simulation-note">
                Hypothetical results, not live performance.
              </p>
              {lastTest && (
                <p className="current-experiment-name">{text(lastTest.name)}</p>
              )}
              {lastTest && lastTest.engine_version !== 2 && (
                <p className="notice">
                  Earlier simulator result. Rerun this experiment with the
                  corrected engine.
                </p>
              )}
              <SeriesChart
                title="Simulated equity"
                series={[
                  {
                    name: "Strategy",
                    points: rows(record(lastTest?.state).equity).map((p) => ({
                      x: text(p.timestamp ?? p.date),
                      y: number(p.equity),
                    })),
                  },
                  {
                    name: "Benchmark",
                    points: rows(lastTest?.benchmark_curve).map((p) => ({
                      x: text(p.timestamp ?? p.date),
                      y: number(p.equity),
                    })),
                  },
                ]}
              />
            </aside>
          </div>

          <div className="portfolio-columns">
            <section aria-labelledby="watchlist-title">
              <h2 id="watchlist-title" className="section-title">
                Your watchlist
              </h2>
              {preferences.watchlist.length ? (
                <ul className="current-watchlist">
                  {preferences.watchlist.map((symbol) => (
                    <li key={symbol}>{symbol}</li>
                  ))}
                </ul>
              ) : (
                <p className="quiet-note">No symbols yet.</p>
              )}
              <button
                type="button"
                className="text-action"
                onClick={() => openTool("watchlist")}
              >
                Manage watchlist <span aria-hidden="true">↗</span>
              </button>
            </section>
            <section aria-labelledby="activity-title">
              <h2 id="activity-title" className="section-title">
                Portfolio activity
              </h2>
              {transactions.length ? (
                <div className="table-scroll">
                  <table>
                    <caption className="sr-only">
                      Recent transactions for {portfolio?.name}
                    </caption>
                    <thead>
                      <tr>
                        {["Date", "Type", "Asset", "Shares", "Amount"].map(
                          (title) => (
                            <th key={title} scope="col">
                              {title}
                            </th>
                          ),
                        )}
                      </tr>
                    </thead>
                    <tbody>
                      {transactions
                        .slice(-6)
                        .reverse()
                        .map((transaction, index) => (
                          <tr key={transaction.external_id || index}>
                            <td>{transaction.timestamp.slice(0, 10)}</td>
                            <td>{transaction.type}</td>
                            <td>{transaction.symbol || "—"}</td>
                            <td>{transaction.quantity ?? "—"}</td>
                            <td>{transaction.amount ?? "—"}</td>
                          </tr>
                        ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="quiet-note">No transactions yet.</p>
              )}
            </section>
          </div>
        </section>
      </div>
    </>
  );
}
