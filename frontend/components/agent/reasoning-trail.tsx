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
import type { Job } from "@/lib/client";
import { Evidence } from "./evidence";

/** The model's own text, shown only when it was recorded. */
function ReasoningPart({ text, live }: { text: string; live?: boolean }) {
  return (
    <section className="trail-part trail-reasoning">
      <h3>Model reasoning{live ? " so far" : ""}</h3>
      <p className="trail-note">
        Written by the model while it worked. It is not a recorded fact and is
        not checked against your records.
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
            <p className="trail-note">Recorded by the app as the work ran.</p>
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
 * The reply in progress: its recorded steps as they happen, with the marmot
 * busy beside them. The model's reasoning text appears only if the job
 * carries it.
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
  return (
    <section
      className="field-message streaming-reply live-reply"
      aria-label="Reply in progress"
    >
      <header className="live-head">
        <MarmotAvatar size="md" working />
        <div>
          <p className="card-kind">Working on your question</p>
          <p className="live-now" role="status">
            {trail.current}
          </p>
        </div>
        <button type="button" onClick={() => onStop(job.id)}>
          Stop
        </button>
      </header>
      <progress max="1" value={job.progress} aria-label="Reply progress" />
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
    </section>
  );
}
