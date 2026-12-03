"use client";
import type { ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import { MarmotAvatar } from "@/components/marmot-avatar";
import {
  finishedTrail,
  hasTrail,
  liveTrail,
  trailSummary,
} from "@/lib/reasoning";
import { label } from "@/lib/format";
import { hostOf } from "@/lib/links";
import type { Job } from "@/lib/client";
import { Evidence } from "./evidence";

/** The model's own text, shown only when it was recorded. */
function ReasoningPart({ text, live }: { text: string; live?: boolean }) {
  return (
    <section className="trail-part trail-reasoning">
      <h3>Model reasoning{live ? " so far" : ""}</h3>
      <p className="trail-note">
        The model’s own notes, not checked against your records.
      </p>
      <div
        className="reasoning-text"
        tabIndex={0}
        role="region"
        aria-label="Model reasoning text"
      >
        {text}
      </div>
    </section>
  );
}

export interface TrailEvidence {
  kind: string;
  id: string;
  anchor?: string;
}

/**
 * The collapsed "how I worked this out" trail on a finished entry: one ordered
 * record of the steps, tools, saved results, document passages and checks
 * behind it.
 */
export function FinishedTrail({
  entryId,
  meta,
  evidence,
  recordedJob,
  title,
  render,
}: {
  entryId: number;
  meta: unknown;
  /** Saved records cited in the text, or used by a tool. */
  evidence: TrailEvidence[];
  /** The job whose recorded result this entry reports, for research results. */
  recordedJob?: string;
  title: string;
  render: (v: unknown) => ReactNode;
}) {
  const trail = finishedTrail(meta);
  const toolReports = new Set(
    trail.tools.map((t) => t.reportId).filter(Boolean),
  );
  const cited = evidence.filter(
    (e) => !(e.kind === "report" && toolReports.has(e.id)),
  );
  if (!hasTrail(trail) && !evidence.length && !recordedJob) return null;
  const summary = [
    trailSummary(trail),
    cited.length
      ? cited.length + (cited.length === 1 ? " record" : " records")
      : "",
    recordedJob ? "recorded result" : "",
  ]
    .filter(Boolean)
    .join(" · ");
  const evidenceFor = (reportId?: string) =>
    evidence.find((e) => e.kind === "report" && e.id === reportId);
  return (
    <details className="trail">
      <summary>
        <span>{title}</span>
        {summary && <small>{summary}</small>}
      </summary>
      <div className="trail-body">
        {trail.reasoning && <ReasoningPart text={trail.reasoning} />}
        {trail.steps.length > 0 && (
          <section className="trail-part">
            <h3>What was done</h3>
            <ol className="trail-steps">
              {trail.steps.map((s, i) => (
                <li key={i} data-state="done">
                  <span className="trail-role">{s.role}</span>
                  <span>{s.activity}</span>
                </li>
              ))}
            </ol>
          </section>
        )}
        {trail.tools.length > 0 && (
          <section className="trail-part">
            <h3>Tools used</h3>
            <ul className="trail-list">
              {trail.tools.map((t, i) => {
                const saved = evidenceFor(t.reportId);
                return (
                  <li key={i}>
                    <strong>{label(t.name)}</strong>
                    {t.inputs && <small>{t.inputs}</small>}
                    {t.error && <small role="alert">{t.error}</small>}
                    {saved && (
                      <Evidence
                        kind={saved.kind}
                        id={saved.id}
                        anchor={saved.anchor}
                        render={render}
                      />
                    )}
                  </li>
                );
              })}
            </ul>
          </section>
        )}
        {cited.length > 0 && (
          <section className="trail-part">
            <h3>Records cited</h3>
            <div className="trail-evidence">
              {cited.map((e) => (
                <Evidence
                  key={e.kind + e.id}
                  kind={e.kind}
                  id={e.id}
                  anchor={e.anchor}
                  render={render}
                />
              ))}
            </div>
          </section>
        )}
        {recordedJob && (
          <section className="trail-part">
            <h3>Recorded run</h3>
            <Evidence kind="job" id={recordedJob} render={render} />
          </section>
        )}
        {trail.passages.length > 0 && (
          <section className="trail-part">
            <h3>Document sources used</h3>
            {trail.passages.map((p, i) => (
              <blockquote key={i} id={"passage-" + entryId + "-" + i}>
                <strong>
                  {p.name} · page {p.page}
                </strong>
                <p>{p.text}</p>
              </blockquote>
            ))}
          </section>
        )}
        {trail.web.length > 0 && (
          <section className="trail-part">
            <h3>Web sources used</h3>
            <ul className="trail-list trail-web">
              {trail.web.map((w, i) => (
                <li key={i} id={"web-" + entryId + "-" + i}>
                  {w.href ? (
                    <a href={w.href} target="_blank" rel="noreferrer">
                      {w.title || hostOf(w.href)}
                      <span aria-hidden="true"> ↗</span>
                    </a>
                  ) : (
                    <strong>{w.title || "Web source"}</strong>
                  )}
                  {w.server && <small>{w.server}</small>}
                  {w.snippet && <small>{w.snippet}</small>}
                </li>
              ))}
            </ul>
          </section>
        )}
        {(trail.retrieval || trail.seconds !== undefined || trail.warning) && (
          <section className="trail-part">
            <h3>Checks</h3>
            {(trail.retrieval || trail.seconds !== undefined) && (
              <p className="trail-note">
                {trail.retrieval &&
                  `Retrieval: ${trail.retrieval.mode} · ${trail.retrieval.passages} ${trail.retrieval.passages === 1 ? "passage" : "passages"}`}
                {trail.retrieval && trail.seconds !== undefined && " · "}
                {trail.seconds !== undefined &&
                  `${trail.seconds.toFixed(1)}s to answer`}
              </p>
            )}
            {trail.warning && <p className="trail-warning">{trail.warning}</p>}
          </section>
        )}
      </div>
    </details>
  );
}

/**
 * The reply in progress, as the marmot "typing": three quiet dots in its
 * bubble. The steps it has recorded so far open from the line beneath, with
 * the model's reasoning text only if the job carries it. Stop stays in reach.
 */
export function LiveReply({
  job,
  onStop,
}: {
  job: Job;
  onStop: (id: string) => void;
}) {
  const trail = liveTrail(job.details, job.message);
  const last = trail.steps.length - 1;
  const showCurrent =
    trail.current && trail.steps.at(-1)?.activity !== trail.current;
  const count = trail.steps.length + (showCurrent ? 1 : 0);
  return (
    <li
      className="msg marmot streaming-reply"
      data-side="marmot"
      aria-label="Reply in progress"
    >
      <div className="msg-avatar">
        <MarmotAvatar size="sm" working />
      </div>
      <div className="msg-col">
        <div className="bubble typing">
          <span className="typing-dots" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          <span className="sr-only">Quantara is writing a reply.</span>
        </div>
        <div className="live-row">
          <details className="trail live-trail">
            <summary>
              <span role="status">{trail.current}</span>
              {count > 0 && (
                <small>{count === 1 ? "1 step" : count + " steps"}</small>
              )}
            </summary>
            <div className="trail-body">
              <progress
                max="1"
                value={job.progress}
                aria-label="Reply progress"
              />
              <ol className="trail-steps live" aria-label="Steps so far">
                {trail.steps.map((s, i) => (
                  <li
                    key={i}
                    data-state={i === last && !showCurrent ? "active" : "done"}
                  >
                    <span className="trail-role">{s.role}</span>
                    <span>{s.activity}</span>
                  </li>
                ))}
                {showCurrent && (
                  <li data-state="active">
                    <span className="trail-role">Now</span>
                    <span>{trail.current}</span>
                  </li>
                )}
              </ol>
              {trail.retrieval && (
                <p className="trail-note">Retrieval: {trail.retrieval}</p>
              )}
              {job.message && job.message !== trail.current && (
                <p className="trail-note">{job.message}</p>
              )}
              {trail.reasoning && <ReasoningPart text={trail.reasoning} live />}
              {trail.draft && (
                <section className="trail-part">
                  <h3>Reply preview · checking sources</h3>
                  <ReactMarkdown skipHtml>{trail.draft}</ReactMarkdown>
                </section>
              )}
            </div>
          </details>
          <button
            type="button"
            className="stop-chip"
            onClick={() => onStop(job.id)}
          >
            Stop
          </button>
        </div>
      </div>
    </li>
  );
}
