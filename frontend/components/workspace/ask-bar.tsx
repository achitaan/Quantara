"use client";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { ToolPicker } from "@/components/tool-picker";
import { upload } from "@/lib/client";
import type { SuggestionAction } from "@/lib/briefing";
import type { ToolId } from "@/lib/research-tools";
import { useBriefing, useSuggestionRunner } from "./use-briefing";
import { ProposalCards } from "./proposal-cards";
import { useWorkspace } from "./workspace-provider";

const chipIcons: Record<SuggestionAction["kind"], ReactNode> = {
  tool: (
    <>
      <rect x="4.5" y="4.5" width="6" height="6" rx="1.6" />
      <rect x="13.5" y="4.5" width="6" height="6" rx="1.6" />
      <rect x="4.5" y="13.5" width="6" height="6" rx="1.6" />
      <rect x="13.5" y="13.5" width="6" height="6" rx="1.6" />
    </>
  ),
  "catch-up": (
    <path d="M12 4v5m0 6v5M4 12h5m6 0h5M7 7l2.5 2.5m5 5L17 17M17 7l-2.5 2.5m-5 5L7 17" />
  ),
  retry: <path d="M19 12a7 7 0 1 1-2.1-5M19 4.5V8h-3.5" />,
  ask: (
    <path d="M5 6.5A2.5 2.5 0 0 1 7.5 4h9A2.5 2.5 0 0 1 19 6.5v6a2.5 2.5 0 0 1-2.5 2.5H11l-4 3.5V15h-.5A2.5 2.5 0 0 1 4 12.5Z" />
  ),
};

/** A few suggestions from the account's real state, as pills. */
function Chips() {
  const briefing = useBriefing();
  const run = useSuggestionRunner();
  const list = briefing.suggestions.slice(0, 3);
  if (!list.length) return null;
  return (
    <ul className="chips" aria-label="Suggestions">
      {list.map((s) => (
        <li key={s.id}>
          <button
            type="button"
            className="chip"
            title={s.reason}
            onClick={() => run(s.action)}
          >
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.7"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              {chipIcons[s.action.kind]}
            </svg>
            <span className="chip-text">{s.title}</span>
            {s.detail && <small>{s.detail}</small>}
          </button>
        </li>
      ))}
    </ul>
  );
}

/**
 * The message box, on every screen. On Today, before anything has been said,
 * it sits under the greeting with the suggestions beneath it (`home`);
 * otherwise it is pinned to the bottom, like a messaging app, with the
 * suggestions just above. A message sent from another screen takes you to
 * Today, where the reply appears as it is written.
 */
export function AskBar({ variant = "dock" }: { variant?: "dock" | "home" }) {
  const {
    agent,
    surface,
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

  // Moving from the centred box to the pinned one keeps you typing.
  useEffect(() => {
    if (variant === "dock" && agent.sentAt && Date.now() - agent.sentAt < 4000)
      textarea.current?.focus();
    // Only when this box has just appeared.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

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
  const chips = surface === "today" ? <Chips /> : null;

  return (
    <div className={"ask-bar " + variant}>
      <div className="ask-inner">
        {surface === "today" && <ProposalCards />}
        {variant === "dock" && chips}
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
          className="composer"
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
          <div className="composer-row">
            <button
              type="button"
              className="round"
              aria-label="Tools"
              title="Tools"
              aria-expanded={toolsOpen}
              aria-haspopup="dialog"
              onClick={(e) => showPicker(e.currentTarget)}
            >
              <svg viewBox="0 0 24 24" aria-hidden>
                <path d="M12 5v14M5 12h14" />
              </svg>
            </button>
            <button
              type="button"
              className="round"
              onClick={() => file.current?.click()}
              aria-label="Attach research PDF"
              title="Attach research PDF"
            >
              <svg viewBox="0 0 24 24" aria-hidden>
                <path d="m8 13 6-6a3 3 0 0 1 4 4l-8 8a5 5 0 1 1-7-7l9-9" />
              </svg>
            </button>
            <button
              type="button"
              className="round"
              aria-label="Context"
              title="Research context"
              aria-expanded={scopeOpen}
              onClick={() => {
                showTools(false);
                showScope((v) => !v);
              }}
            >
              <svg viewBox="0 0 24 24" aria-hidden>
                <path d="M4 8h9M17 8h3M4 16h3M11 16h9" />
                <circle cx="15" cy="8" r="2" />
                <circle cx="9" cy="16" r="2" />
              </svg>
            </button>
            <button
              type="button"
              className="pill-toggle"
              aria-pressed={agent.deepResearch}
              title="Take longer, use more sources and steps"
              onClick={() => agent.setDeepResearch(!agent.deepResearch)}
            >
              <svg viewBox="0 0 24 24" aria-hidden>
                {agent.deepResearch ? (
                  <path d="m5 12.5 4.5 4.5L19 7.5" />
                ) : (
                  <>
                    <circle cx="10.5" cy="10.5" r="5.5" />
                    <path d="m15 15 5 5M8.5 10.5h4M10.5 8.5v4" />
                  </>
                )}
              </svg>
              Deep research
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
              className="round send-btn"
              aria-label="Send message"
              disabled={!draft.trim() || sending || !!chat}
            >
              <svg viewBox="0 0 24 24" aria-hidden>
                <path d="M12 19V5m-6 6 6-6 6 6" />
              </svg>
            </button>
          </div>
        </form>
        {variant === "home" && chips}
      </div>
    </div>
  );
}
