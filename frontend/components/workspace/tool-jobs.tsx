import { label } from "@/lib/format";
import { useWorkspace } from "./workspace-provider";

export function ToolJobs() {
  const { submit, toolJobs } = useWorkspace();
  return (
    <>
      {toolJobs.length > 0 && (
        <div className="job-list">
          {toolJobs.map((j) => (
            <div className="job" key={j.id}>
              <div>
                <strong>{label(j.operation)}</strong>
                <span>{j.message}</span>
              </div>
              <progress max="1" value={j.progress} />
              <button
                onClick={() => void submit("jobs/" + j.id + "/cancel", {})}
              >
                Cancel
              </button>
            </div>
          ))}
        </div>
      )}
    </>
  );
}
