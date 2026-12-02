import { CurrentHero, CurrentOverview } from "@/components/current-overview";
import { SeriesChart } from "@/components/research-charts";
import { record, rows } from "@/lib/client";
import { number, text } from "@/lib/format";
import { useWorkspace } from "./workspace-provider";

export function Overview() {
  const {
    portfolios,
    datasets,
    strategies,
    backtests,
    reports,
    busy,
    preferences,
    submit,
    changeContext,
    openInAssistant,
    navigate,
    portfolio,
    lastTest,
  } = useWorkspace();
  return (
    <>
      <CurrentHero
        portfolios={portfolios}
        portfolio={portfolio}
        onSelect={(id) => void changeContext("portfolio_id", id)}
      />
      <div className="content current-content current-overview-content">
        <CurrentOverview
          portfolio={portfolio}
          watchlist={preferences.watchlist}
          backtests={backtests}
          reports={reports}
          datasetCount={datasets.length}
          strategyCount={strategies.length}
          busy={busy}
          onNavigate={navigate}
          onDemo={() => void submit("demo", {})}
          onWatchlist={() => openInAssistant("watchlist")}
          onPortfolioAction={(action) =>
            openInAssistant(
              action === "risk"
                ? "risk"
                : portfolio
                  ? "ledger"
                  : "portfolio-create",
            )
          }
          simulation={
            <>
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
            </>
          }
        />
        <footer>
          <span className="current-footer-brand">
            Quantara <small>Invest with intention.</small>
          </span>
          <span>Local-first · Reproducible history · Virtual execution</span>
        </footer>
      </div>
    </>
  );
}
