"use client";
import { useState, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import { api, record } from "@/lib/client";
import { label } from "@/lib/format";

/** Strips citation tags from recorded text before it is shown. */
export const stripCitations = (text: string) =>
  text.replace(
    /\[(?:report|entry|dataset|portfolio|backtest|doc):[^\]]+\]/g,
    "",
  );

/** Opens every collapsed section around an element, then scrolls to it. */
export function revealAnchor(id: string) {
  const target = document.getElementById(id);
  if (!target) return false;
  for (
    let node: Element | null = target;
    node;
    node = node.parentElement?.closest("details") ?? null
  )
    if (node instanceof HTMLDetailsElement) node.open = true;
  target.scrollIntoView({ block: "center" });
  return true;
}

const summaries: Record<string, string> = {
  job: "Inspect recorded result",
  entry: "Read original update",
};

/**
 * A saved record (a result, report, dataset or earlier update) that opens in
 * place. It loads only when opened, exactly as the recorded evidence did
 * before the redesign.
 */
export function Evidence({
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
    [inputs, setInputs] = useState<[string, string][]>([]),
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
              if (kind === "job")
                setInputs(
                  Object.entries(record(record(v).arguments))
                    .filter(([, x]) =>
                      ["string", "number", "boolean"].includes(typeof x),
                    )
                    .slice(0, 8)
                    .map(([k, x]) => [label(k), String(x)]),
                );
              setValue(
                kind === "job" || kind === "report" ? record(v).result : v,
              );
            })
            .catch((e) => setError(e.message));
      }}
    >
      <summary>{summaries[kind] ?? "Open " + kind}</summary>
      {error ? (
        <p role="alert">{error}</p>
      ) : value === undefined ? (
        <p>Loading evidence…</p>
      ) : (
        <>
          {inputs.length > 0 && (
            <dl className="evidence-inputs">
              {inputs.map(([k, v]) => (
                <div key={k}>
                  <dt>{k}</dt>
                  <dd>{v}</dd>
                </div>
              ))}
            </dl>
          )}
          {kind === "entry" && typeof evidence.content === "string" ? (
            <>
              <ReactMarkdown skipHtml>
                {stripCitations(evidence.content)}
              </ReactMarkdown>
              {evidence.role === "action" &&
                typeof sourceMeta.job_id === "string" && (
                  <Evidence kind="job" id={sourceMeta.job_id} render={render} />
                )}
              {Array.from(
                new Set(
                  [...evidence.content.matchAll(/\[report:([^\]]+)\]/g)].map(
                    (match) => match[1],
                  ),
                ),
              ).map((reportId) => (
                <Evidence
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
