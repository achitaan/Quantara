import { api } from "@/lib/client";
import { number, text, label } from "@/lib/format";
import { get } from "./form-data";
import { Field, Panel } from "./shared";
import { useWorkspace } from "./workspace-provider";

export function AssistantTools() {
  const {
    section,
    documents,
    reports,
    setResult,
    busy,
    submit,
    form,
    fileChange,
    selectSection,
  } = useWorkspace();
  return (
    <>
      {section === "documents" && (
        <>
          <Panel subtitle="Give the assistant sources it can cite by page.">
            <label className="file">
              Import a research PDF
              <input
                type="file"
                accept=".pdf"
                onChange={(e) =>
                  void fileChange("documents/pdf", e.target.files?.[0])
                }
              />
            </label>
            <form
              onSubmit={form((d) =>
                api("documents", {
                  name: get(d, "name"),
                  text: get(d, "text"),
                }),
              )}
            >
              <Field name="name" title="Source title" value="Research notes" />
              <label className="field">
                <span>Source text</span>
                <textarea name="text" required />
              </label>
              <button disabled={busy}>Save source</button>
            </form>
            <div className="source-list">
              {documents.map((d) => (
                <div key={d.id}>
                  <span>▤</span>
                  <div>
                    <strong>{text(d.name)}</strong>
                    <small>Page {number(d.page)}</small>
                  </div>
                </div>
              ))}
            </div>
            <button
              onClick={() => void submit("documents/reindex", {})}
              disabled={busy || !documents.length}
            >
              Build local embedding index
            </button>
            <small>
              Text search works before indexing. Embeddings require the optional
              local model dependencies.
            </small>
          </Panel>
        </>
      )}
      {section === "reports" && (
        <>
          {reports.length ? (
            <div className="button-row">
              {reports.map((r) => (
                <button key={r.id} onClick={() => setResult(r.result)}>
                  {label(text(r.name))} · {r.id.slice(0, 6)}
                </button>
              ))}
            </div>
          ) : (
            <p>No saved analyses yet.</p>
          )}
        </>
      )}
      {section === "demo" && (
        <>
          <p>
            Load a synthetic portfolio, market history, and strategies into this
            account.
          </p>
          <div className="tool-links">
            <button
              className="primary"
              disabled={busy}
              onClick={() => void submit("demo", {})}
            >
              Load demo data
            </button>
            <button onClick={() => selectSection("holdings")}>
              View holdings
            </button>
          </div>
        </>
      )}
    </>
  );
}
