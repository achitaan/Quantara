"use client";
import type { ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import { MarmotAvatar } from "@/components/marmot-avatar";
import { record, rows } from "@/lib/client";
import { arrivalFor, entryTitle } from "@/lib/briefing";
import { label } from "@/lib/format";
import { hostOf, markdownUrl, safeHref } from "@/lib/links";
import { routineLabels, routineOf } from "@/lib/routines";
import { findTool, type ToolId } from "@/lib/research-tools";
import { clock, dayLabel, type ThreadMessage } from "@/lib/thread";
import type { WatchPreset } from "@/components/workspace/workspace-provider";
import type { Entry } from "@/components/workspace/agent-state";
import { Evidence, revealAnchor } from "./evidence";
import { FinishedTrail, type TrailEvidence } from "./reasoning-trail";

type Open = (tool: ToolId, preset?: WatchPreset) => void;

/** What was recorded about how a sent message fared, from its job. */
export type Delivery =
  | { state: "sent" }
  | { state: "stopped"; jobId: string; error: string };

const kindByRole: Record<string, string> = {
  watch: "Price alert",
  brief: "Closing brief",
  action: "Research result",
};

/** The small caption on a message the marmot sent on its own. */
export function captionFor(entry: Entry): string | null {
  const routine = routineOf(entry.meta);
  if (routine) return routineLabels[routine];
  return kindByRole[entry.role] ?? null;
}

const icons: Record<string, ReactNode> = {
  watch: (
    <path d="M12 4a5 5 0 0 0-5 5v3l-1.5 3h13L17 12V9a5 5 0 0 0-5-5Zm-2 13a2 2 0 0 0 4 0" />
  ),
  brief: (
    <>
      <circle cx="12" cy="12" r="3.2" />
      <path d="M12 4v1.8M12 18.2V20M4 12h1.8M18.2 12H20M6.3 6.3l1.3 1.3M16.4 16.4l1.3 1.3M6.3 17.7l1.3-1.3M16.4 7.6l1.3-1.3" />
    </>
  ),
  action: <path d="M5 19V9m5 10V5m5 14v-7m5 7V8" />,
  routine: (
    <>
      <circle cx="12" cy="12" r="7.5" />
      <path d="M12 8v4l2.5 1.5" />
    </>
  ),
};

function Icon({ name }: { name: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {icons[name]}
    </svg>
  );
}

/**
 * One message in the thread. Yours sit on the right in the accent colour; the
 * marmot's sit on the left beside its avatar. What the marmot sent on its own
 * (alerts, briefs, routine posts, results) carries a small caption naming
 * the kind. Rich content (results, news, document sources, the steps behind
 * a reply) hangs under the bubble like a shared attachment.
 */
export function Message({
  item,
  render,
  open,
  ask,
  actionable = false,
  delivery,
  onRetry,
  now,
}: {
  item: ThreadMessage<Entry>;
  render: (v: unknown) => ReactNode;
  open: Open;
  /** Sends a follow-up question, from a suggested next step. */
  ask?: (prompt: string) => void;
  /** True for the newest message, the only one that offers next steps. */
  actionable?: boolean;
  delivery?: Delivery;
  onRetry: (jobId: string) => void;
  now: number;
}) {
  const { entry, side } = item;
  const meta = record(entry.meta),
    tools = rows(meta.tools),
    news = rows(meta.news);
  const preset = record(meta.watch_draft);
  const watchDraft: WatchPreset | undefined = meta.watch_draft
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
  // Outside sources (a search server, a public data source): links only when plain http(s).
  const webSources = rows(meta.web_sources);
  const webById = new Map(webSources.map((w) => [String(w.id), w]));
  const webNumber = new Map<string, number>();
  const webLinks = webSources.flatMap((w, i) => {
    const href = safeHref(w.url);
    return href
      ? [
          {
            key: String(w.id ?? i),
            href,
            title:
              typeof w.title === "string" && w.title.trim()
                ? w.title.trim()
                : hostOf(href),
            server: typeof w.server === "string" ? w.server : "",
            snippet: typeof w.snippet === "string" ? w.snippet : "",
          },
        ]
      : [];
  });
  const titleOf = new Map(webLinks.map((w) => [markdownUrl(w.href), w.title]));
  const actions = rows(meta.suggested_actions).flatMap((a) => {
    const prompt = typeof a.prompt === "string" ? a.prompt.trim() : "";
    const tool = findTool(
      typeof a.tool === "string" ? a.tool.replaceAll("_", "-") : undefined,
    );
    const text =
      typeof a.label === "string" && a.label.trim()
        ? a.label.trim()
        : (tool?.name ?? "");
    return text && (prompt || tool) ? [{ text, prompt, tool }] : [];
  });
  const deep = meta.deep_research === true;
  const body = entry.content
    .replace(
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
    )
    .replace(/\[web:([A-Za-z0-9_-]+)\]/g, (raw, id: string) => {
      const href = safeHref(webById.get(id)?.url);
      if (!href) return raw;
      if (!webNumber.has(id))
        webNumber.set(id, cited.size + webNumber.size + 1);
      return "[Source " + webNumber.get(id) + "](" + markdownUrl(href) + ")";
    });
  const evidence: TrailEvidence[] = refs.map((ref) => {
    const split = ref.indexOf("/");
    return {
      kind: ref.slice(0, split),
      id: ref.slice(split + 1),
      anchor: cited.get(ref.replace("/", ":")),
    };
  });
  const caption = captionFor(entry);
  const routine = routineOf(meta);
  const iconName = routine ? "routine" : entry.role;
  const jobId =
    entry.role === "action" && typeof meta.job_id === "string"
      ? meta.job_id
      : undefined;
  const at = entry.created_at;
  const sender = side === "you" ? "You" : "Quantara";
  const spoken = [
    sender,
    caption,
    at ? dayLabel(at, now) + " " + clock(at) : null,
  ]
    .filter(Boolean)
    .join(", ");
  const kind = side === "you" ? "question" : arrivalFor(entry).kind;

  return (
    <li
      className={
        "msg " +
        side +
        " " +
        item.position +
        (item.avatar ? " first-of-group" : "")
      }
      id={"entry-" + entry.id}
      tabIndex={-1}
      data-side={side}
      data-role={entry.role}
      data-kind={kind}
      data-routine={routine}
    >
      {side === "marmot" && (
        <div className="msg-avatar">
          {item.avatar && <MarmotAvatar size="sm" />}
        </div>
      )}
      <div className="msg-col">
        {item.question && (
          <p className="msg-quote">
            <span aria-hidden="true">↩</span>{" "}
            {entryTitle(item.question.content, 70)}
          </p>
        )}
        <div
          className="bubble"
          title={at ? dayLabel(at, now) + " " + clock(at) : undefined}
        >
          <span className="sr-only">{spoken}. </span>
          {caption && (
            <p className="bubble-kind" data-kind={iconName}>
              <Icon name={iconName} />
              {caption}
              {meta.legacy_title ? ` · ${String(meta.legacy_title)}` : ""}
              {deep && <span className="deep-badge">Deep research</span>}
            </p>
          )}
          {!caption && deep && (
            <p className="bubble-kind" data-kind="deep">
              <span className="deep-badge">Deep research</span>
            </p>
          )}
          <div className="bubble-body">
            <ReactMarkdown
              skipHtml
              components={{
                a: ({ href, children }) => {
                  if (href && /^https?:\/\//i.test(href))
                    return (
                      <a
                        href={href}
                        target="_blank"
                        rel="noreferrer"
                        title={titleOf.get(href)}
                      >
                        {children}
                      </a>
                    );
                  return (
                    <a
                      href={href}
                      onClick={(event) => {
                        if (
                          !href?.startsWith("#") ||
                          !Array.from(cited.values()).includes(href.slice(1))
                        )
                          return;
                        if (revealAnchor(href.slice(1))) event.preventDefault();
                      }}
                    >
                      {children}
                    </a>
                  );
                },
              }}
            >
              {body}
            </ReactMarkdown>
          </div>
        </div>
        {meta.warning ? (
          <p className="attach warning">{String(meta.warning)}</p>
        ) : null}
        {jobId && (
          <div
            className="attach result"
            data-operation={String(meta.operation ?? "")}
          >
            <p className="attach-title">
              <Icon name="action" />
              <span>
                {meta.operation ? label(String(meta.operation)) : "Result"}
              </span>
            </p>
            <Evidence kind="job" id={jobId} render={render} />
          </div>
        )}
        {news.length > 0 && (
          <ul className="attach-news">
            {news.map((n, i) => (
              <li key={i} className="attach">
                {typeof n.url === "string" && /^https?:\/\//i.test(n.url) ? (
                  <a href={n.url} target="_blank" rel="noreferrer">
                    {String(n.text)}
                  </a>
                ) : (
                  String(n.text)
                )}{" "}
                <small>{String(n.available_at)}</small>
              </li>
            ))}
          </ul>
        )}
        {webLinks.length > 0 && (
          <ul className="web-sources" aria-label="Web sources">
            {webLinks.map((w) => (
              <li key={w.key}>
                <a
                  className="source-chip"
                  href={w.href}
                  target="_blank"
                  rel="noreferrer"
                  title={w.snippet || w.href}
                >
                  <span className="source-chip-title">{w.title}</span>
                  {w.server && <span className="soft-pill">{w.server}</span>}
                  <span aria-hidden="true">↗</span>
                </a>
              </li>
            ))}
          </ul>
        )}
        {linkedTool && (
          <button
            type="button"
            className="attach tool-chip"
            onClick={() => open(linkedTool.id, watchDraft)}
          >
            {linkedTool.name} <span aria-hidden="true">↗</span>
          </button>
        )}
        {side === "marmot" && (
          <FinishedTrail
            entryId={entry.id}
            meta={meta}
            evidence={evidence}
            title={
              entry.role === "assistant"
                ? "How I worked this out"
                : "How this was produced"
            }
            render={render}
          />
        )}
        {side === "marmot" && actionable && actions.length > 0 && (
          <ul className="action-chips" aria-label="Suggested next steps">
            {actions.map((a, i) => (
              <li key={i}>
                <button
                  type="button"
                  className="chip"
                  onClick={() =>
                    a.prompt && ask ? ask(a.prompt) : a.tool && open(a.tool.id)
                  }
                >
                  {a.text}
                </button>
              </li>
            ))}
          </ul>
        )}
        {delivery?.state === "sent" && <p className="msg-status">Sent</p>}
        {delivery?.state === "stopped" && (
          <p className="msg-status stopped" role="status">
            {delivery.error || "Response stopped."}{" "}
            <button type="button" onClick={() => onRetry(delivery.jobId)}>
              Retry
            </button>
          </p>
        )}
      </div>
    </li>
  );
}

/** A quiet line between messages: the day when it changed, and the time. */
export function Stamp({
  at,
  newDay,
  now,
}: {
  at: string;
  newDay: boolean;
  now: number;
}) {
  return (
    <li className="stamp">
      <time dateTime={new Date(at).toISOString()}>
        {newDay ? <strong>{dayLabel(at, now)}</strong> : null} {clock(at)}
      </time>
    </li>
  );
}
