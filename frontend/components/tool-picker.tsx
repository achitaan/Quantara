"use client";
import { useEffect, useRef, useState } from "react";
import { tools, suggestedTools, type ToolId } from "@/lib/research-tools";

const groups = [
  "Suggested",
  ...new Set(tools.map((tool) => tool.group)),
  "All tools",
];

export function ToolPicker({
  onSelect,
  onDismiss,
}: {
  onSelect: (id: ToolId) => void;
  onDismiss: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState("");
  const [group, setGroup] = useState("Suggested");
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const results = tools.filter((tool) => {
    if (terms.length) {
      const text = [tool.name, tool.description, tool.group]
        .join(" ")
        .toLowerCase();
      return terms.every((word) => text.includes(word));
    }
    if (group === "Suggested") return suggestedTools.includes(tool.id);
    return group === "All tools" || group === tool.group;
  });
  if (!terms.length && group === "Suggested")
    results.sort(
      (a, b) => suggestedTools.indexOf(a.id) - suggestedTools.indexOf(b.id),
    );
  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    search.current?.focus();
    return () => el.close();
  }, []);
  useEffect(() => {
    list.current?.scrollTo(0, 0);
  }, [group, query]);
  function chooseGroup(next: string) {
    setGroup(next);
    setQuery("");
  }
  return (
    <dialog
      ref={dialog}
      className="tool-picker"
      aria-labelledby="tool-picker-title"
      onCancel={(event) => {
        event.preventDefault();
        onDismiss();
      }}
      onClick={(event) => {
        if (event.target === dialog.current) {
          const box = dialog.current.getBoundingClientRect();
          if (
            event.clientX < box.left ||
            event.clientX > box.right ||
            event.clientY < box.top ||
            event.clientY > box.bottom
          )
            onDismiss();
        }
      }}
    >
      <header>
        <h2 id="tool-picker-title">Research tools</h2>
        <button
          className="tool-close"
          type="button"
          aria-label="Close tools"
          onClick={onDismiss}
        >
          ×
        </button>
      </header>
      <label className="tool-search">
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
          ref={search}
          type="search"
          aria-label="Search tools"
          placeholder="Search tools…"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "ArrowDown") {
              event.preventDefault();
              list.current?.querySelector("button")?.focus();
            }
            if (event.key === "Enter" && results.length === 1) {
              event.preventDefault();
              onSelect(results[0].id);
            }
          }}
        />
      </label>
      <div className="tool-browser">
        <nav aria-label="Tool groups">
          {groups.map((item) => (
            <button
              key={item}
              aria-pressed={!terms.length && item === group}
              onClick={() => chooseGroup(item)}
            >
              {item}
            </button>
          ))}
        </nav>
        <label className="tool-group-select">
          Browse
          <select
            value={terms.length ? "" : group}
            onChange={(e) => chooseGroup(e.target.value)}
          >
            {terms.length > 0 && (
              <option value="" disabled>
                Search results
              </option>
            )}
            {groups.map((item) => (
              <option key={item}>{item}</option>
            ))}
          </select>
        </label>
        <div className="tool-matches" ref={list}>
          <h3>{terms.length ? "Search results" : group}</h3>
          {results.map((tool) => (
            <button
              className="tool-match"
              key={tool.id}
              aria-labelledby={"tool-label-" + tool.id}
              aria-describedby={"tool-hint-" + tool.id}
              onClick={() => onSelect(tool.id)}
            >
              <span>
                <strong id={"tool-label-" + tool.id}>{tool.name}</strong>
                <span id={"tool-hint-" + tool.id}>{tool.description}</span>
              </span>
              <span aria-hidden="true">↗</span>
            </button>
          ))}
          {!results.length && (
            <p role="status">
              No tools match “{query}”.{" "}
              <button
                onClick={() => {
                  setQuery("");
                  search.current?.focus();
                }}
              >
                Clear search
              </button>
            </p>
          )}
        </div>
      </div>
    </dialog>
  );
}
