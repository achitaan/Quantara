export const tools = [
  {
    id: "catch-up",
    name: "Catch me up",
    group: "Research library",
    description: "A recap of what is new.",
  },
  {
    id: "holdings",
    name: "View holdings",
    group: "Portfolio",
    description: "Positions and recorded cash.",
  },
  {
    id: "portfolio-create",
    name: "Create a portfolio",
    group: "Portfolio",
    description: "Start a ledger with opening cash.",
  },
  {
    id: "ledger",
    name: "Manage transactions",
    group: "Portfolio",
    description: "Import holdings or review the ledger.",
  },
  {
    id: "risk",
    name: "Analyze portfolio risk",
    group: "Portfolio",
    description: "Measure risk, compare allocations.",
  },
  {
    id: "watches",
    name: "Set a market watch",
    group: "Markets",
    description: "Price alerts and a closing brief.",
  },
  {
    id: "watchlist",
    name: "Edit watchlist",
    group: "Markets",
    description: "Choose the symbols you follow.",
  },
  {
    id: "market-import",
    name: "Import price history",
    group: "Markets",
    description: "Historical bars from CSV.",
  },
  {
    id: "market-fetch",
    name: "Fetch price history",
    group: "Markets",
    description: "Download bars from a provider.",
  },
  {
    id: "market-library",
    name: "Browse market data",
    group: "Markets",
    description: "Saved datasets and coverage.",
  },
  {
    id: "headline",
    name: "Classify a headline",
    group: "Markets",
    description: "Score a headline or import signals.",
  },
  {
    id: "news",
    name: "Fetch market news",
    group: "Markets",
    description: "Dated headlines for your symbols.",
  },
  {
    id: "signal-evaluate",
    name: "Evaluate news impact",
    group: "Markets",
    description: "Test signals against later prices.",
  },
  {
    id: "signals",
    name: "Browse signals",
    group: "Markets",
    description: "Saved news and sentiment.",
  },
  {
    id: "backtest",
    name: "Run a backtest",
    group: "Strategies",
    description: "Replay a strategy on historical prices.",
  },
  {
    id: "experiments",
    name: "Review backtests",
    group: "Strategies",
    description: "Saved simulations and trades.",
  },
  {
    id: "strategy-create",
    name: "Create a strategy",
    group: "Strategies",
    description: "Define rules, symbols, rebalancing.",
  },
  {
    id: "strategies",
    name: "Browse strategies",
    group: "Strategies",
    description: "See saved rules and their parameters.",
  },
  {
    id: "paper-create",
    name: "Create a paper account",
    group: "Strategies",
    description: "A virtual account for testing.",
  },
  {
    id: "paper",
    name: "Manage paper accounts",
    group: "Strategies",
    description: "Start, pause, inspect.",
  },
  {
    id: "train",
    name: "Train a policy",
    group: "Strategies",
    description: "Train and evaluate a PPO or DDPG model.",
  },
  {
    id: "models",
    name: "Review trained models",
    group: "Strategies",
    description: "Saved models and evaluations.",
  },
  {
    id: "cash-import",
    name: "Import cash flow",
    group: "Planning",
    description: "Income and spending from a file.",
  },
  {
    id: "forecast",
    name: "Forecast cash flow",
    group: "Planning",
    description: "Project balances, spot shortfalls.",
  },
  {
    id: "tax",
    name: "Research Canadian tax",
    group: "Planning",
    description: "Cost base and potential losses.",
  },
  {
    id: "documents",
    name: "Manage documents",
    group: "Research library",
    description: "PDFs and notes for cited answers.",
  },
  {
    id: "reports",
    name: "Review saved analyses",
    group: "Research library",
    description: "Reopen reports and evidence.",
  },
  {
    id: "memory",
    name: "Edit memory",
    group: "Research library",
    description: "Review or forget preferences.",
  },
  {
    id: "demo",
    name: "Load research demo",
    group: "Research library",
    description: "Synthetic records to explore.",
  },
  {
    id: "covariance",
    name: "Covariance & PCA",
    group: "Quant & statistics",
    description: "Shrinkage covariance and effective bets.",
  },
  {
    id: "distribution",
    name: "Return distribution",
    group: "Quant & statistics",
    description: "Skew, kurtosis, normality and Sortino.",
  },
  {
    id: "cointegration",
    name: "Pairs & cointegration",
    group: "Quant & statistics",
    description: "Engle-Granger test, z-score, half-life.",
  },
  {
    id: "regime",
    name: "Volatility regime",
    group: "Quant & statistics",
    description: "Rolling vol, EWMA and correlation spikes.",
  },
  {
    id: "monte-carlo",
    name: "Monte Carlo stress",
    group: "Quant & statistics",
    description: "Bootstrap vs normal drawdown fan.",
  },
  {
    id: "hrp",
    name: "Hierarchical weights",
    group: "Quant & statistics",
    description: "Clustered HRP, no matrix inversion.",
  },
  {
    id: "adaptive-allocation",
    name: "Adaptive allocation",
    group: "Quant & statistics",
    description: "HRP vs shrunk GMV by condition number.",
  },
  {
    id: "sec-filings",
    name: "SEC EDGAR filings",
    group: "Data sources",
    description: "Recent 10-K, 10-Q and 8-K filings.",
  },
  {
    id: "fred-series",
    name: "FRED macro data",
    group: "Data sources",
    description: "Treasury yields, CPI, Fed Funds, VIX.",
  },
  {
    id: "arxiv-papers",
    name: "arXiv quant papers",
    group: "Data sources",
    description: "Search quantitative finance research.",
  },
  {
    id: "fundamentals",
    name: "Company fundamentals",
    group: "Data sources",
    description: "Valuation, margins and 52-week range.",
  },
  {
    id: "experiment-journal",
    name: "Experiment journal",
    group: "Research lab",
    description: "Frozen holdout, walk-forward, DSR and PIT audit.",
  },
  {
    id: "regime-diagnostics",
    name: "Regime diagnostics",
    group: "Research lab",
    description: "Causal vol, trend, Markov states and CUSUM breaks.",
  },
  {
    id: "forecast-compare",
    name: "Forecast comparison",
    group: "Research lab",
    description: "Walk-forward CRPS, calibration, DM test and Qwen.",
  },
  {
    id: "portfolio-attribution",
    name: "P&L & factor attribution",
    group: "Research lab",
    description: "Cost drag, Brinson-Fachler and HAC factor betas.",
  },
  {
    id: "anomaly-scan",
    name: "Anomaly scanner (FDR)",
    group: "Research lab",
    description: "Benjamini-Hochberg causal market anomaly scan.",
  },
] as const;

export type ResearchTool = (typeof tools)[number];
export type ToolId = ResearchTool["id"];
export const suggestedTools: readonly ToolId[] = [
  "catch-up",
  "holdings",
  "backtest",
  "watches",
  "documents",
];
const legacyActions: Record<string, ToolId> = {
  Overview: "holdings",
  Portfolio: "holdings",
  "Market data": "market-library",
  Strategies: "strategy-create",
  Simulator: "backtest",
  "Paper trading": "paper",
  Signals: "signals",
  "Cash flow": "cash-import",
  "Tax research": "tax",
  Models: "train",
  Documents: "documents",
  "Market watches": "watches",
  Memory: "memory",
};

export function findTool(value: unknown) {
  if (typeof value !== "string") return undefined;
  return tools.find(
    (tool) => tool.id === value || tool.id === legacyActions[value],
  );
}
