import { record } from "@/lib/client";
import { isQuantTool } from "./quant-tools";
import { Result } from "./result";
import { Panel } from "./shared";
import { useWorkspace } from "./workspace-provider";

export function RecordedResult() {
  const { section, result } = useWorkspace();
  return (
    <>
      {section &&
        !["backtest", "experiments", "train", "models"].includes(section) &&
        !isQuantTool(section) &&
        result !== null &&
        !record(result).operation && (
          <Panel title="Recorded result">
            <Result value={result} />
          </Panel>
        )}
    </>
  );
}
