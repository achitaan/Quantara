"use client";
import type { ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import { MarmotAvatar } from "@/components/marmot-avatar";
import { record, rows, type Job } from "@/lib/client";
import { arrivalFor } from "@/lib/briefing";
import { routineLabels, routineOf } from "@/lib/routines";
import { findTool, type ToolId } from "@/lib/research-tools";
import type { WatchPreset } from "@/components/workspace/workspace-provider";
import type { Entry } from "@/components/workspace/agent-state";
import { revealAnchor } from "./evidence";
import {
  FinishedTrail,
  LiveReply,
  type TrailEvidence,
} from "./reasoning-trail";

type Open = (tool: ToolId, preset?: WatchPreset) => void;

const kindText: Record<string, string> = {
  user: "You asked",
  assistant: "Quantara",
  watch: "Price alert",
  brief: "Closing brief",
  action: "Research result",
};

function stamp(value?: string) {
  const at = value ? new Date(value) : null;
  if (!at || Number.isNaN(at.getTime())) return null;
  return (
    <time dateTime={at.toISOString()}>
      {at.toLocaleString(undefined, {
        month: "short",
        day: "numeric",
        hour: "numeric",
        minute: "2-digit",
      })}
    </time>
  );
}

/** One entry of the activity feed, authored by the marmot (or by you). */
export function EntryCard({
  entry,
  render,
  open,
}: {
  entry: Entry;
  render: (v: unknown) => ReactNode;
  open: Open;
}) {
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
  const evidence: TrailEvidence[] = refs.map((ref) => {
    const split = ref.indexOf("/");
    return {
      kind: ref.slice(0, split),
      id: ref.slice(split + 1),
      anchor: cited.get(ref.replace("/", ":")),
    };
  });
  const isUser = entry.role === "user";
  const kind = arrivalFor(entry);
  const routine = routineOf(meta);
  return (
    <article
      className={
        "field-message message " +
        entry.role +
        " card" +
        (isUser ? " card-question" : "")
      }
      data-kind={
        isUser
          ? "question"
          : routine
            ? entry.role === "brief"
              ? "brief"
              : "routine"
            : entry.role
      }
      data-routine={routine}
      id={"entry-" + entry.id}
      tabIndex={-1}
    >
      <header className="card-head">
        {isUser ? null : <MarmotAvatar size="sm" />}
        <p className="card-kind">
          <span>
            {routine
              ? routineLabels[routine]
              : (kindText[entry.role] ?? kind.label)}
          </span>
        </p>
        {meta.legacy_title ? <small>{String(meta.legacy_title)}</small> : null}
        {stamp(entry.created_at)}
      </header>
      <div className="card-body">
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
                  if (revealAnchor(href.slice(1))) event.preventDefault();
                }}
              >
                {children}
              </a>
            ),
          }}
        >
          {body}
        </ReactMarkdown>
      </div>
      {meta.warning ? <p className="notice">{String(meta.warning)}</p> : null}
      {news.map((n, i) => (
        <p key={i} className="card-news">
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
      {linkedTool && (
        <button
          type="button"
          className="message-tool-link"
          onClick={() => open(linkedTool.id, watchDraft)}
        >
          {linkedTool.name} <span aria-hidden="true">↗</span>
        </button>
      )}
      {!isUser && (
        <FinishedTrail
          entryId={entry.id}
          meta={meta}
          evidence={evidence}
          recordedJob={
            entry.role === "action" && typeof meta.job_id === "string"
              ? meta.job_id
              : undefined
          }
          title={
            entry.role === "assistant"
              ? "How I worked this out"
              : "How this was produced"
          }
          render={render}
        />
      )}
    </article>
  );
}

/**
 * A question with its answer, or with the reply still being worked out. The
 * stop and retry controls for the question's job live here too.
 */
export function Exchange({
  question,
  answer,
  job,
  render,
  open,
  onStop,
  onRetry,
}: {
  question: Entry;
  answer?: Entry;
  job?: Job;
  render: (v: unknown) => ReactNode;
  open: Open;
  onStop: (id: string) => void;
  onRetry: (id: string) => void;
}) {
  const running = job && ["running", "queued"].includes(job.status);
  const stopped = job && ["failed", "cancelled"].includes(job.status);
  return (
    <section className="exchange" aria-label="Question and reply">
      <EntryCard entry={question} render={render} open={open} />
      {running && <LiveReply job={job} onStop={onStop} />}
      {answer && <EntryCard entry={answer} render={render} open={open} />}
      {stopped && (
        <div className="notice">
          {job.error || "Response stopped."}{" "}
          <button type="button" onClick={() => onRetry(job.id)}>
            Retry
          </button>
        </div>
      )}
    </section>
  );
}
