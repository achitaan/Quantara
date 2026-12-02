"use client";
import { useRef, useState } from "react";
import { ToolPicker } from "@/components/tool-picker";
import { upload } from "@/lib/client";
import type { ToolId } from "@/lib/research-tools";
import { useWorkspace } from "./workspace-provider";

/**
 * The ask bar: always available, on every screen. Asking a question is one
 * of several things you can do, so it sits at the bottom edge rather than
 * being the page. A message sent from another screen takes you to Today,
 * where the reply's steps appear as they happen.
 */
export function AskBar() {
  const {
    agent,
    openTool,
    portfolios,
    datasets,
    selectedPortfolio,
    selectedDataset,
    useRag,
    changeContext,
    refresh,
  } = useWorkspace();
  const [toolsOpen, showTools] = useState(false),
    [scopeOpen, showScope] = useState(false);
  const textarea = useRef<HTMLTextAreaElement>(null),
    file = useRef<HTMLInputElement>(null),
    trigger = useRef<HTMLElement | null>(null);
  const { draft, setDraft, sending, chat, error, setError } = agent;

  function showPicker(from: HTMLElement) {
    trigger.current = from;
    showScope(false);
    showTools(true);
  }
  function dismissPicker() {
    showTools(false);
    requestAnimationFrame(() => trigger.current?.focus());
  }
  function open(tool: ToolId) {
    showTools(false);
    showScope(false);
    if (tool === "catch-up") void agent.catchUp();
    else openTool(tool);
  }
  async function submit() {
    showTools(false);
    showScope(false);
    await agent.send();
    textarea.current?.focus();
  }

  return (
    <div className="ask-bar">
      <div className="ask-inner">
        {scopeOpen && (
          <div className="action-picker field-scope">
            <div className="picker-head">
              <strong>Research context</strong>
              <button
                type="button"
                onClick={() => showScope(false)}
                aria-label="Close context"
              >
                ×
              </button>
            </div>
            <fieldset>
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
            </fieldset>
          </div>
        )}
        {toolsOpen && <ToolPicker onSelect={open} onDismiss={dismissPicker} />}
        {error && (
          <div role="alert" className="error">
            {error}
            <button
              type="button"
              aria-label="Dismiss"
              onClick={() => setError("")}
            >
              ×
            </button>
          </div>
        )}
        <form
          className="ask-form"
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <textarea
            id="ask-input"
            ref={textarea}
            aria-label="Message Quantara"
            placeholder="Ask Quantara…"
            value={draft}
            rows={1}
            maxLength={32000}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (
                e.key === "Enter" &&
                !e.shiftKey &&
                !e.nativeEvent.isComposing
              ) {
                e.preventDefault();
                void submit();
              }
              if (e.key === "/" && !draft && !e.nativeEvent.isComposing) {
                e.preventDefault();
                showPicker(e.currentTarget);
              }
            }}
          />
          <div className="ask-controls">
            <button
              type="button"
              aria-expanded={toolsOpen}
              aria-haspopup="dialog"
              onClick={(e) => showPicker(e.currentTarget)}
            >
              <b aria-hidden>＋</b> Tools
            </button>
            <button
              type="button"
              className="attach-btn"
              onClick={() => file.current?.click()}
              aria-label="Attach research PDF"
            >
              <svg viewBox="0 0 24 24" aria-hidden>
                <path d="m8 13 6-6a3 3 0 0 1 4 4l-8 8a5 5 0 1 1-7-7l9-9" />
              </svg>
            </button>
            <button
              type="button"
              aria-expanded={scopeOpen}
              onClick={() => {
                showTools(false);
                showScope((v) => !v);
              }}
            >
              Context
            </button>
            <input
              hidden
              ref={file}
              type="file"
              accept="application/pdf"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f)
                  void upload("documents/pdf", f)
                    .then(() => refresh())
                    .then(() => open("documents"))
                    .catch((e) => setError(e.message));
                e.target.value = "";
              }}
            />
            <button
              className="send-btn"
              aria-label="Send message"
              disabled={!draft.trim() || sending || !!chat}
            >
              <svg viewBox="0 0 24 24" aria-hidden>
                <path d="M12 19V5m-6 6 6-6 6 6" />
              </svg>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
