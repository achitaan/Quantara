import { FieldChat } from "@/components/field-chat";
import { upload } from "@/lib/client";
import { number, text } from "@/lib/format";
import { Result } from "./result";
import { ToolPanels } from "./tool-panels";
import { useWorkspace } from "./workspace-provider";

export function Conversation({ user }: { user: string }) {
  const {
    section,
    conversation,
    portfolios,
    datasets,
    jobs,
    health,
    selectedPortfolio,
    selectedDataset,
    useRag,
    liveJobs,
    setJobs,
    setPendingJobs,
    refresh,
    changeContext,
    selectSection,
  } = useWorkspace();
  return (
    <div hidden={!conversation} className="conversation-surface">
      <FieldChat
        key={user}
        visible={conversation}
        activeAction={section}
        onAction={selectSection}
        jobs={jobs.map((j) =>
          j.status === "queued" || j.status === "running"
            ? liveJobs[j.id] || j
            : j,
        )}
        onJob={(j) => {
          setJobs((old) => [...old.filter((x) => x.id !== j.id), j]);
          setPendingJobs((ids) => [...new Set([...ids, j.id])]);
        }}
        portfolio={selectedPortfolio}
        dataset={selectedDataset}
        useRag={useRag}
        contextControls={
          <>
            <label>
              Portfolio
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
            </label>
            <label>
              Market history
              <select
                value={selectedDataset}
                onChange={(e) =>
                  void changeContext("dataset_id", e.target.value)
                }
              >
                {datasets.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <input
                type="checkbox"
                checked={useRag}
                onChange={(e) =>
                  void changeContext("use_rag", e.target.checked)
                }
              />{" "}
              Search document library
            </label>
          </>
        }
        modelStatus={
          health.model_ready
            ? text(health.model) +
              " · " +
              number(health.context_tokens) / 1024 +
              "K context"
            : "Local workspace · research tools available"
        }
        render={(v) => <Result value={v} />}
        onFile={async (f) => {
          await upload("documents/pdf", f);
          await refresh();
        }}
      >
        <ToolPanels />
      </FieldChat>
    </div>
  );
}
