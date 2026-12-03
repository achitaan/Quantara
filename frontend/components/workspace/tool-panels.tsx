import { AssistantTools } from "./assistant-tools";
import { CashflowTools } from "./cashflow-tools";
import { MarketTools } from "./market-tools";
import { ModelTools } from "./model-tools";
import { PaperTools } from "./paper-tools";
import { PortfolioTools } from "./portfolio-tools";
import { QuantTools } from "./quant-tools";
import { RecordedResult } from "./recorded-result";
import { SignalTools } from "./signal-tools";
import { SimulationTools } from "./simulation-tools";
import { StrategyTools } from "./strategy-tools";
import { TaxTools } from "./tax-tools";
import { ToolJobs } from "./tool-jobs";

/** The active tool's body, rendered inside the conversation's tool area. */
export function ToolPanels() {
  return (
    <>
      <ToolJobs />
      <PortfolioTools />
      <MarketTools />
      <StrategyTools />
      <SimulationTools />
      <PaperTools />
      <SignalTools />
      <CashflowTools />
      <TaxTools />
      <ModelTools />
      <QuantTools />
      <AssistantTools />
      <RecordedResult />
    </>
  );
}
