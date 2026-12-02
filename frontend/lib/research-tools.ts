export const tools = [
  {
    id: "catch-up",
    name: "Catch me up",
    group: "Research library",
    description:
      "Summarize new alerts, closing briefs, and completed research in chat.",
  },
  {
    id: "holdings",
    name: "View holdings",
    group: "Portfolio",
    description: "See positions, share counts, and recorded cash.",
  },
  {
    id: "portfolio-create",
    name: "Create a portfolio",
    group: "Portfolio",
    description: "Start a ledger with an opening cash deposit.",
  },
  {
    id: "ledger",
    name: "Manage transactions",
    group: "Portfolio",
    description: "Import a holdings CSV or inspect the transaction ledger.",
  },
  {
    id: "risk",
    name: "Analyze portfolio risk",
    group: "Portfolio",
    description: "Measure risk or compare allocation methods.",
  },
  {
    id: "watches",
    name: "Set a market watch",
    group: "Markets",
    description: "Get price alerts and a closing brief in chat.",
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
    description: "Validate and save historical bars from CSV.",
  },
  {
    id: "market-fetch",
    name: "Fetch price history",
    group: "Markets",
    description: "Download market bars from a data provider.",
  },
  {
    id: "market-library",
    name: "Browse market data",
    group: "Markets",
    description: "Inspect saved datasets, intervals, and coverage.",
  },
  {
    id: "headline",
    name: "Classify a headline",
    group: "Markets",
    description: "Score a headline or import timestamped signals.",
  },
  {
    id: "news",
    name: "Fetch market news",
    group: "Markets",
    description: "Import dated Alpaca headlines for selected symbols.",
  },
  {
    id: "signal-evaluate",
    name: "Evaluate news impact",
    group: "Markets",
    description: "Test recorded signals against later prices.",
  },
  {
    id: "signals",
    name: "Browse signals",
    group: "Markets",
    description: "Inspect saved news, sentiment scores, and sources.",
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
    description: "Inspect saved simulations, equity charts, and trades.",
  },
  {
    id: "strategy-create",
    name: "Create a strategy",
    group: "Strategies",
    description: "Define trading rules, symbols, and rebalancing.",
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
    description: "Set up a virtual account for replay or forward testing.",
  },
  {
    id: "paper",
    name: "Manage paper accounts",
    group: "Strategies",
    description: "Start, pause, or inspect virtual trading.",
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
    description: "Inspect saved checkpoints and held-out evaluations.",
  },
  {
    id: "cash-import",
    name: "Import cash flow",
    group: "Planning",
    description: "Add income and spending from a file or sandbox.",
  },
  {
    id: "forecast",
    name: "Forecast cash flow",
    group: "Planning",
    description: "Project balances and check for shortfalls.",
  },
  {
    id: "tax",
    name: "Research Canadian tax",
    group: "Planning",
    description: "Review adjusted cost base and potential losses.",
  },
  {
    id: "documents",
    name: "Manage documents",
    group: "Research library",
    description: "Attach PDFs or save text for cited answers.",
  },
  {
    id: "reports",
    name: "Review saved analyses",
    group: "Research library",
    description: "Reopen reports and inspect their evidence.",
  },
  {
    id: "memory",
    name: "Edit memory",
    group: "Research library",
    description: "Review, correct, or forget a saved preference.",
  },
  {
    id: "demo",
    name: "Load research demo",
    group: "Research library",
    description: "Add synthetic records to explore the research tools.",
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
