import type { CurrentSection } from "@/components/current-overview";
import type { ToolId } from "@/lib/research-tools";

export const workspaceTools: Record<CurrentSection, readonly ToolId[]> = {
  Overview: [],
  Portfolio: ["holdings", "ledger", "portfolio-create", "risk"],
  "Market data": [
    "market-library",
    "market-import",
    "market-fetch",
    "watchlist",
    "watches",
  ],
  Strategies: ["strategies", "strategy-create"],
  Simulator: ["backtest", "experiments"],
  "Paper trading": ["paper", "paper-create"],
  Signals: ["signals", "signal-evaluate", "news", "headline"],
  "Cash flow": ["forecast", "cash-import"],
  "Tax research": ["tax"],
  Models: ["models", "train"],
  Assistant: ["memory", "reports", "demo", "documents", "catch-up"],
};
export const workspaceSections = Object.keys(
  workspaceTools,
) as CurrentSection[];

export const methods = [
  "equal_weight",
  "mean_variance",
  "min_volatility",
  "risk_parity",
  "black_litterman",
  "cvar",
];
