"use client";
import { useMemo, useState } from "react";
import { MarmotPortrait } from "@/components/marmot-avatar";
import { addressFor } from "@/lib/surfaces";
import { suggestedTools, tools, type ToolId } from "@/lib/research-tools";
import { useSurfaceFocus } from "./use-surface-focus";
import { useWorkspace } from "./workspace-provider";

type Tool = (typeof tools)[number];
const groups = [...new Set(tools.map((t) => t.group))];

function matches(query: string) {
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  return (tool: Tool) =>
    terms.every((word) =>
      [tool.name, tool.description, tool.group]
        .join(" ")
        .toLowerCase()
        .includes(word),
    );
}

/** One tool as a link to its own address (or a button, for the catch-up action). */
function ToolLink({
  tool,
  scope,
  large = false,
  onChoose,
}: {
  tool: Tool;
  scope: string;
  large?: boolean;
  onChoose: (id: ToolId) => void;
}) {
  const label = scope + "-label-" + tool.id,
    hint = scope + "-hint-" + tool.id;
  const props = {
    className: large ? "tool-tile" : "tool-row",
    "aria-labelledby": label,
    "aria-describedby": hint,
  };
  const body = (
    <>
      <span>
        <strong id={label}>{tool.name}</strong>
        <span id={hint}>{tool.description}</span>
      </span>
      <span aria-hidden="true">↗</span>
    </>
  );
  return tool.id === "catch-up" ? (
    <button type="button" {...props} onClick={() => onChoose(tool.id)}>
      {body}
    </button>
  ) : (
    <a
      {...props}
      href={addressFor("tools", tool.id)}
      onClick={(event) => {
        if (event.metaKey || event.ctrlKey || event.shiftKey) return;
        event.preventDefault();
        onChoose(tool.id);
      }}
    >
      {body}
    </a>
  );
}

/** Every research tool, grouped and searchable. */
export function ToolsSurface() {
  const { openTool, agent } = useWorkspace();
  const title = useSurfaceFocus<HTMLHeadingElement>();
  const [query, setQuery] = useState("");
  const found = useMemo(() => tools.filter(matches(query)), [query]);
  const searching = query.trim().length > 0;
  const start = suggestedTools.map((id) => tools.find((t) => t.id === id)!);

  function choose(id: ToolId) {
    if (id === "catch-up") void agent.catchUp();
    else openTool(id);
  }

  return (
    <div className="tools-surface">
      <section className="tools-hero" aria-labelledby="tools-title">
        <div className="tools-hero-copy">
          <p className="eyebrow">TOOLS</p>
          <h1 id="tools-title" ref={title} tabIndex={-1}>
            Everything I can do for you.
          </h1>
          <p className="today-lead">
            {tools.length} tools in {groups.length} groups. Open one here, or
            press <kbd>/</kbd> in the ask bar from anywhere.
          </p>
          <label className="tools-search">
            <span className="sr-only">Search the tools list</span>
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.7"
              aria-hidden="true"
            >
              <circle cx="10.5" cy="10.5" r="6.5" />
              <path d="m16 16 5 5" />
            </svg>
            <input
              type="search"
              placeholder="Search tools…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && found.length === 1) {
                  e.preventDefault();
                  choose(found[0].id);
                }
              }}
            />
          </label>
        </div>
        <MarmotPortrait className="tools-portrait" />
      </section>

      <div className="tools-body">
        {searching ? (
          <section aria-labelledby="tools-results">
            <h2 id="tools-results" className="section-title">
              Search results
            </h2>
            {found.length ? (
              <div className="tool-rows">
                {found.map((t) => (
                  <ToolLink
                    key={t.id}
                    tool={t}
                    scope="found"
                    onChoose={choose}
                  />
                ))}
              </div>
            ) : (
              <p className="quiet-note" role="status">
                No tools match “{query}”.{" "}
                <button
                  type="button"
                  className="text-action"
                  onClick={() => setQuery("")}
                >
                  Clear search
                </button>
              </p>
            )}
          </section>
        ) : (
          <>
            <section aria-labelledby="tools-start">
              <h2 id="tools-start" className="section-title">
                Start with these
              </h2>
              <div className="tool-tiles">
                {start.map((t) => (
                  <ToolLink
                    key={t.id}
                    tool={t}
                    scope="start"
                    large
                    onChoose={choose}
                  />
                ))}
              </div>
            </section>
            {groups.map((group) => (
              <section key={group} aria-labelledby={"group-" + group}>
                <h2 id={"group-" + group} className="section-title">
                  {group}
                </h2>
                <div className="tool-rows">
                  {tools
                    .filter((t) => t.group === group)
                    .map((t) => (
                      <ToolLink
                        key={t.id}
                        tool={t}
                        scope={"group"}
                        onChoose={choose}
                      />
                    ))}
                </div>
              </section>
            ))}
          </>
        )}
      </div>
    </div>
  );
}
