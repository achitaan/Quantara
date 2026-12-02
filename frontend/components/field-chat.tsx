"use client";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import ReactMarkdown from "react-markdown";
import { Marmot } from "./marmot";
import { ToolPicker } from "./tool-picker";
import { findTool, type ToolId } from "@/lib/research-tools";
import { FieldTools } from "./field-tools";
import { api, record, rows, type Job } from "@/lib/client";
import type { components } from "@/lib/api-types";

type Entry = components["schemas"]["Message"];
type History = components["schemas"]["History"];
type WatchDraft = Partial<
  Pick<components["schemas"]["SavedWatch"], "symbol" | "direction" | "percent">
>;
function Detail({
  kind,
  id,
  anchor,
  render,
}: {
  kind: string;
  id: string;
  anchor?: string;
  render: (value: unknown) => ReactNode;
}) {
  const [value, setValue] = useState<unknown>(),
    [error, setError] = useState("");
  const evidence = record(value);
  const sourceMeta = record(evidence.meta);
  return (
    <details
      id={anchor}
      className="chat-evidence"
      onToggle={(e) => {
        if (e.currentTarget.open && value === undefined)
          void api(
            kind === "job"
              ? "jobs/" + id
              : "companion/evidence/" + kind + "/" + encodeURIComponent(id),
          )
            .then((v) => {
              setError("");
              setValue(
                kind === "job"
                  ? record(v).result
                  : kind === "report"
                    ? record(v).result
                    : v,
              );
            })
            .catch((e) => setError(e.message));
      }}
    >
      <summary>
        {kind === "job"
          ? "Inspect recorded result"
          : kind === "entry"
            ? "Read original update"
            : "Open " + kind}
      </summary>
      {error ? (
        <p role="alert">{error}</p>
      ) : value === undefined ? (
        <p>Loading evidence…</p>
      ) : (
        <>
          {kind === "entry" && typeof evidence.content === "string" ? (
            <>
              <ReactMarkdown skipHtml>
                {evidence.content.replace(
                  /\[(?:report|entry|dataset|portfolio|backtest|doc):[^\]]+\]/g,
                  "",
                )}
              </ReactMarkdown>
              {evidence.role === "action" &&
                typeof sourceMeta.job_id === "string" && (
                  <Detail kind="job" id={sourceMeta.job_id} render={render} />
                )}
              {Array.from(
                new Set(
                  [...evidence.content.matchAll(/\[report:([^\]]+)\]/g)].map(
                    (match) => match[1],
                  ),
                ),
              ).map((reportId) => (
                <Detail
                  key={reportId}
                  kind="report"
                  id={reportId}
                  render={render}
                />
              ))}
            </>
          ) : (
            render(value)
          )}
          {record(value).engine_version &&
          typeof record(value).id === "string" ? (
            <a href={"/api/backtests/" + record(value).id + "/trades.csv"}>
              Download trades CSV
            </a>
          ) : null}
        </>
      )}
    </details>
  );
}
function Message({
  entry,
  render,
  open,
}: {
  entry: Entry;
  render: (v: unknown) => ReactNode;
  open: (a: ToolId, watchDraft?: WatchDraft) => void;
}) {
  const meta = record(entry.meta),
    tools = rows(meta.tools),
    news = rows(meta.news),
    steps = rows(meta.steps);
  const preset = record(meta.watch_draft);
  const watchDraft: WatchDraft | undefined = meta.watch_draft
    ? {
        symbol: typeof preset.symbol === "string" ? preset.symbol : undefined,
        direction:
          preset.direction === "above" || preset.direction === "below"
            ? preset.direction
            : undefined,
        percent:
          typeof preset.percent === "number" ? preset.percent : undefined,
      }
    : undefined;
  const linkedTool = findTool(meta.tool_id) ?? findTool(meta.open_action);
  const refs = Array.from(
    new Set(
      [
        ...entry.content.matchAll(
          /\[(report|backtest|dataset|portfolio|entry):([^\]]+)\]/g,
        ),
      ].map((m) => m[1] + "/" + m[2]),
    ),
  );
  for (const t of tools)
    if (
      typeof t.report_id === "string" &&
      !refs.includes("report/" + t.report_id)
    )
      refs.push("report/" + t.report_id);
  const passages = rows(meta.sources);
  const cited = new Map<string, string>();
  refs.forEach((ref, i) =>
    cited.set(ref.replace("/", ":"), "source-" + entry.id + "-" + i),
  );
  passages.forEach((p, i) =>
    cited.set(
      "doc:" + p.document_id + ":p" + p.page,
      "passage-" + entry.id + "-" + i,
    ),
  );
  const body = entry.content.replace(
    /\[((?:doc|report|backtest|dataset|portfolio|entry):[^\]]+)\]/g,
    (raw, ref: string) => {
      const id = cited.get(ref);
      return id
        ? "[Source " +
            (Array.from(cited.keys()).indexOf(ref) + 1) +
            "](#" +
            id +
            ")"
        : raw;
    },
  );
  return (
    <article
      className={"field-message message " + entry.role}
      id={"entry-" + entry.id}
    >
      <div className="message-by">
        {entry.role === "user"
          ? "You"
          : entry.role === "brief"
            ? "Closing brief"
            : entry.role === "watch"
              ? "Market watch"
              : entry.role === "action"
                ? "Research result"
                : "Quantara"}
        {meta.legacy_title ? <small>{String(meta.legacy_title)}</small> : null}
      </div>
      <ReactMarkdown
        skipHtml
        components={{
          a: ({ href, children }) => (
            <a
              href={href}
              onClick={(event) => {
                if (
                  !href?.startsWith("#") ||
                  !Array.from(cited.values()).includes(href.slice(1))
                )
                  return;
                const target = document.getElementById(href.slice(1));
                if (target) {
                  event.preventDefault();
                  const details = target.closest("details");
                  if (details) details.open = true;
                  target.scrollIntoView({ block: "center" });
                }
              }}
            >
              {children}
            </a>
          ),
        }}
      >
        {body}
      </ReactMarkdown>
      {meta.warning ? <p className="notice">{String(meta.warning)}</p> : null}
      {linkedTool && (
        <button
          className="message-tool-link"
          onClick={() => open(linkedTool.id, watchDraft)}
        >
          {linkedTool.name} <span aria-hidden="true">↗</span>
        </button>
      )}
      {rows(meta.sources).length > 0 && (
        <details>
          <summary>Document sources used</summary>
          {rows(meta.sources).map((s, i) => (
            <blockquote key={i} id={"passage-" + entry.id + "-" + i}>
              <strong>
                {String(s.name)} · page {String(s.page)}
              </strong>
              <p>{String(s.text)}</p>
            </blockquote>
          ))}
        </details>
      )}
      {news.map((n, i) => (
        <p key={i}>
          {typeof n.url === "string" && /^https?:\/\//i.test(n.url) ? (
            <a href={n.url} target="_blank" rel="noreferrer">
              {String(n.text)}
            </a>
          ) : (
            String(n.text)
          )}{" "}
          <small>{String(n.available_at)}</small>
        </p>
      ))}
      {(steps.length > 0 || typeof meta.retrieval_mode === "string") && (
        <details>
          <summary>Research steps</summary>
          {typeof meta.retrieval_mode === "string" && (
            <small>
              Retrieval: {meta.retrieval_mode.replaceAll("_", " ")} ·{" "}
              {passages.length} passages
              {typeof meta.latency_seconds === "number"
                ? " · " + meta.latency_seconds.toFixed(1) + "s"
                : ""}
            </small>
          )}
          {steps.map((s, i) => (
            <div key={i}>
              {String(s.role)} · {String(s.activity)}
            </div>
          ))}
        </details>
      )}
      {refs.map((ref) => {
        const split = ref.indexOf("/");
        return (
          <Detail
            anchor={cited.get(ref.replace("/", ":"))}
            key={ref}
            kind={ref.slice(0, split)}
            id={ref.slice(split + 1)}
            render={render}
          />
        );
      })}
      {entry.role === "action" && typeof meta.job_id === "string" && (
        <Detail kind="job" id={meta.job_id} render={render} />
      )}
    </article>
  );
}

export function FieldChat({
  visible,
  activeAction,
  onAction,
  jobs,
  onJob,
  portfolio,
  dataset,
  useRag,
  contextControls,
  modelStatus,
  render,
  children,
  onFile,
}: {
  visible: boolean;
  activeAction: ToolId | null;
  onAction: (a: ToolId | null) => void;
  jobs: Job[];
  onJob: (j: Job) => void;
  portfolio: string;
  dataset: string;
  useRag: boolean;
  contextControls: ReactNode;
  modelStatus: string;
  render: (v: unknown) => ReactNode;
  children: ReactNode;
  onFile: (file: File) => Promise<unknown>;
}) {
  const [entries, setEntries] = useState<Entry[]>([]),
    [before, setBefore] = useState<number | null>(null),
    [loaded, setLoaded] = useState(false);
  const [scopeOpen, showScope] = useState(false);
  const [draft, setDraft] = useState(""),
    [sending, setSending] = useState(false),
    [toolsOpen, showTools] = useState(false),
    [error, setError] = useState("");
  const textarea = useRef<HTMLTextAreaElement>(null),
    file = useRef<HTMLInputElement>(null),
    pane = useRef<HTMLDivElement>(null);
  const sendKey = useRef({ text: "", id: "" }),
    mounted = useRef(false),
    sticky = useRef(true),
    requesting = useRef(false);
  const newest = useRef(0),
    actionArea = useRef<HTMLElement>(null),
    firstLoad = useRef(true);
  const live = jobs.filter(
    (j) => j.status === "running" || j.status === "queued",
  );
  const chat = live.find((j) => j.operation === "chat");
  const refresh = useCallback(async () => {
    if (requesting.current) return;
    requesting.current = true;
    try {
      const initial = firstLoad.current;
      let page: History;
      do {
        page = await api<History>(
          "companion/timeline" + (initial ? "" : "?after=" + newest.current),
        );
        if (!mounted.current) return;
        if (initial) {
          setBefore(page.before ?? null);
          firstLoad.current = false;
        }
        if (page.entries.length) {
          newest.current = Math.max(
            newest.current,
            ...page.entries.map((e) => e.id),
          );
          setEntries((prev) =>
            Array.from(
              new Map(
                [...prev, ...page.entries].map((e) => [e.id, e]),
              ).values(),
            ).sort((a, b) => a.id - b.id),
          );
        }
      } while (!initial && page.entries.length === 40);
      setLoaded(true);
    } finally {
      requesting.current = false;
    }
  }, []);
  useEffect(() => {
    if (!visible) {
      showScope(false);
      showTools(false);
      return;
    }
    mounted.current = true;
    const run = () => {
      if (!document.hidden) void refresh().catch((e) => setError(e.message));
    };
    run();
    const timer = setInterval(run, 4000);
    window.addEventListener("focus", run);
    return () => {
      mounted.current = false;
      clearInterval(timer);
      window.removeEventListener("focus", run);
    };
  }, [refresh, visible]);
  const status = jobs.map((j) => j.id + j.status).join("|");
  useEffect(() => {
    if (visible) void refresh().catch((e) => setError(e.message));
  }, [status, refresh, visible]);
  useEffect(() => {
    if (visible && sticky.current && !activeAction)
      pane.current?.scrollTo({ top: pane.current.scrollHeight });
  }, [entries, chat?.details, activeAction, visible]);
  const tool = findTool(activeAction);
  const toolsTrigger = useRef<HTMLElement | null>(null);
  function showPicker(trigger: HTMLElement) {
    toolsTrigger.current = trigger;
    showScope(false);
    showTools(true);
  }
  function dismissPicker() {
    showTools(false);
    requestAnimationFrame(() => toolsTrigger.current?.focus());
  }
  function focusTool() {
    actionArea.current?.scrollIntoView({ block: "start" });
    actionArea.current
      ?.querySelector<HTMLElement>("h2")
      ?.focus({ preventScroll: true });
  }
  useEffect(() => {
    if (activeAction) focusTool();
  }, [activeAction]);
  const [watchDraft, setWatchDraft] = useState<WatchDraft>();
  function open(action: ToolId, preset?: WatchDraft) {
    setWatchDraft(preset);
    showTools(false);
    showScope(false);
    if (action === "catch-up") {
      if (sending || chat) {
        setError(
          "Your current reply is still running. Try the catch-up when it finishes.",
        );
        return;
      }
      void send("Catch me up");
      return;
    }
    onAction(action);
    if (activeAction === action) requestAnimationFrame(focusTool);
  }
  async function send(shortcut?: string) {
    const message = shortcut ?? draft.trim();
    if (!message || sending || chat) return;
    setSending(true);
    setError("");
    showTools(false);
    showScope(false);
    if (sendKey.current.text !== message)
      sendKey.current = { text: message, id: crypto.randomUUID() };
    try {
      const j = await api<Job>("companion/messages", {
        turn_id: sendKey.current.id,
        message,
        portfolio_id: portfolio || null,
        dataset_id: dataset || null,
        use_rag: useRag,
      });
      onJob(j);
      if (!shortcut)
        setDraft((current) => (current.trim() === message ? "" : current));
      sendKey.current = { text: "", id: "" };
      onAction(null);
      sticky.current = true;
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Message could not be sent.");
    } finally {
      setSending(false);
      textarea.current?.focus();
    }
  }
  async function older() {
    const el = pane.current,
      height = el?.scrollHeight ?? 0;
    try {
      const p = await api<History>("companion/timeline?before=" + before);
      sticky.current = false;
      setEntries((prev) => [...p.entries, ...prev]);
      setBefore(p.before ?? null);
      requestAnimationFrame(() => {
        if (el) el.scrollTop += el.scrollHeight - height;
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : "History unavailable.");
    }
  }
  const welcome = loaded && entries.length === 0 && !activeAction;
  const lastCatchUp = entries.reduce(
    (last, entry) => Math.max(last, Number(entry.meta.catch_up_through) || 0),
    0,
  );
  const newActivity = entries.some(
    (entry) =>
      entry.id > lastCatchUp &&
      ["action", "watch", "brief"].includes(entry.role),
  );
  return (
    <div className="field-chat">
      <div
        className="field-scroll"
        ref={pane}
        onScroll={(e) => {
          const el = e.currentTarget;
          sticky.current =
            el.scrollHeight - el.clientHeight - el.scrollTop < 100;
        }}
      >
        {!visible ? null : welcome ? (
          <div className="field-welcome">
            <div className="character-stage">
              <div className="ground-shadow" />
              <Marmot pose="Welcome" />
            </div>
            <div className="welcome-copy">
              <p className="eyebrow">Assistant</p>
              <h1>
                What are we researching<span>?</span>
              </h1>
              <p>Ask a question or open a research tool.</p>
            </div>
          </div>
        ) : loaded ? (
          <div className="thread-cap">
            <Marmot small pose={chat ? "Research" : "Ready"} />
            <h1>Research conversation</h1>
          </div>
        ) : null}
        <div className="field-transcript">
          {before && (
            <button className="history-link" onClick={() => void older()}>
              Load earlier messages
            </button>
          )}
          {entries.map((entry) => {
            const task =
              entry.role === "user"
                ? jobs.find((j) => j.id === entry.meta.job_id)
                : undefined;
            return (
              <div key={entry.key}>
                <Message entry={entry} render={render} open={open} />
                {task && ["running", "queued"].includes(task.status) && (
                  <div className="field-message streaming-reply" role="status">
                    <strong>{task.message}</strong>
                    {record(task.details).draft ? (
                      <>
                        <small>Reply preview · checking sources</small>
                        <ReactMarkdown skipHtml>
                          {String(record(task.details).draft)}
                        </ReactMarkdown>
                      </>
                    ) : null}
                    <button
                      onClick={() =>
                        void api<Job>("jobs/" + task.id + "/cancel", {})
                          .then(onJob)
                          .catch((e) => setError(e.message))
                      }
                    >
                      Stop
                    </button>
                  </div>
                )}
                {task && ["failed", "cancelled"].includes(task.status) && (
                  <div className="notice">
                    {task.error || "Response stopped."}{" "}
                    <button
                      onClick={() =>
                        void api<Job>("jobs/" + task.id + "/retry", {})
                          .then(onJob)
                          .catch((e) => setError(e.message))
                      }
                    >
                      Retry
                    </button>
                  </div>
                )}
              </div>
            );
          })}
          {tool && (
            <section
              className="action-sheet"
              ref={actionArea}
              key={tool.id}
              aria-labelledby="active-tool-title"
            >
              <div className="action-title">
                <div>
                  <p>{tool.group}</p>
                  <h2 id="active-tool-title" tabIndex={-1}>
                    {tool.name}
                  </h2>
                </div>
                <button
                  className="tool-close"
                  aria-label="Close tool"
                  onClick={() => {
                    onAction(null);
                    textarea.current?.focus();
                  }}
                >
                  ×
                </button>
              </div>
              {activeAction === "memory" || activeAction === "watches" ? (
                <FieldTools
                  key={JSON.stringify(watchDraft) ?? activeAction}
                  preset={watchDraft}
                  mode={activeAction === "memory" ? "Memory" : "Market watches"}
                />
              ) : (
                children
              )}
            </section>
          )}
        </div>
      </div>
      <div className="composer-zone">
        {welcome && (
          <div className="field-prompts">
            {(["holdings", "backtest", "watches"] as const).map((id) => (
              <button key={id} onClick={() => open(id)}>
                {findTool(id)!.name}
                <span aria-hidden>↗</span>
              </button>
            ))}
          </div>
        )}
        {!activeAction && newActivity && !chat && !sending && (
          <div className="catch-up-prompt">
            <button onClick={() => open("catch-up")}>
              Catch me up <span aria-hidden="true">↗</span>
            </button>
          </div>
        )}
        {scopeOpen && (
          <div className="action-picker field-scope">
            <div className="picker-head">
              <strong>Research context</strong>
              <button
                onClick={() => showScope(false)}
                aria-label="Close context"
              >
                ×
              </button>
            </div>
            <fieldset>{contextControls}</fieldset>
          </div>
        )}
        {toolsOpen && <ToolPicker onSelect={open} onDismiss={dismissPicker} />}
        {error && (
          <div role="alert" className="error">
            {error}
            <button aria-label="Dismiss" onClick={() => setError("")}>
              ×
            </button>
          </div>
        )}
        <form
          className="field-composer"
          onSubmit={(e) => {
            e.preventDefault();
            void send();
          }}
        >
          <textarea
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
                void send();
              }
              if (e.key === "/" && !draft && !e.nativeEvent.isComposing) {
                e.preventDefault();
                showPicker(e.currentTarget);
              }
            }}
          />
          <div className="composer-controls">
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
                  void onFile(f)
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
        <div className="composer-foot">
          <span className="status-dot" />
          {modelStatus}
        </div>
      </div>
    </div>
  );
}
