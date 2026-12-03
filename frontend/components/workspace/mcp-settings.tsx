"use client";
import { useCallback, useEffect, useId, useState, type FormEvent } from "react";
import { api } from "@/lib/client";
import type { components } from "@/lib/api-types";
import { problemText } from "@/lib/routines";

type Server = components["schemas"]["McpServerView"];
type Presets = components["schemas"]["SourcePresets"];

/** Short names for the sources that need no key, in the order they are offered. */
const builtIn = [
  { id: "sec", name: "SEC EDGAR", hint: "Recent filings for a US ticker." },
  { id: "fred", name: "FRED", hint: "Treasury yields, CPI and more." },
  { id: "arxiv", name: "arXiv", hint: "Quantitative finance papers." },
  {
    id: "fundamentals",
    name: "Yahoo Finance",
    hint: "Valuation and profitability ratios.",
  },
];

/** One-click starting points for the form. The address stays editable. */
const presets = [
  { id: "exa", name: "Exa", url: "https://mcp.exa.ai/mcp" },
  { id: "brave", name: "Brave Search", url: "http://127.0.0.1:8080/mcp" },
  { id: "local", name: "Custom local", url: "http://127.0.0.1:3333/mcp" },
] as const;

const statusWord: Record<Server["status"], string> = {
  connected: "Connected",
  untested: "Untested",
  error: "Error",
};

function when(value?: string | null) {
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

function useServers() {
  const [servers, setServers] = useState<Server[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const load = useCallback(async () => {
    setLoadError("");
    try {
      const list = await api<Server[]>("companion/mcp");
      if (!Array.isArray(list))
        throw new Error("The server sent something unexpected.");
      setServers(list);
    } catch (e) {
      setLoadError(
        e instanceof Error ? problemText(e.message) : "Could not load.",
      );
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);
  return { servers, setServers, loadError, load };
}

function SourcePills() {
  const [available, setAvailable] = useState<string[] | null>(null);
  useEffect(() => {
    let live = true;
    api<Presets>("sources/presets")
      .then((p) => {
        if (live && Array.isArray(p?.built_in))
          setAvailable(p.built_in.map((s) => s.id));
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, []);
  const list = builtIn.filter((s) => !available || available.includes(s.id));
  return (
    <div className="source-pills">
      <p id="built-in-label">Built in. Ready, no key needed.</p>
      <ul aria-labelledby="built-in-label">
        {list.map((s) => (
          <li key={s.id} title={s.hint}>
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2.2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <path d="m5 12.5 4.5 4.5L19 7.5" />
            </svg>
            {s.name}
          </li>
        ))}
      </ul>
    </div>
  );
}

function ServerCard({
  server,
  onChange,
  onRemoved,
}: {
  server: Server;
  onChange: (next: Server) => void;
  onRemoved: (id: string) => void;
}) {
  const [working, setWorking] = useState<"" | "test" | "toggle" | "remove">("");
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState("");
  const [confirm, setConfirm] = useState(false);
  const tools = server.tools ?? [];

  async function run<T>(
    kind: "test" | "toggle" | "remove",
    action: () => Promise<T>,
    done: (value: T) => void,
  ) {
    setWorking(kind);
    setProblem("");
    setNote("");
    try {
      done(await action());
    } catch (e) {
      setProblem(
        e instanceof Error ? problemText(e.message) : "That did not work.",
      );
    } finally {
      setWorking("");
    }
  }

  const test = () =>
    run(
      "test",
      () => api<Server>("companion/mcp/" + server.id + "/test", {}),
      (next) => {
        onChange(next);
        setNote(next.status === "connected" ? "Test passed." : "");
      },
    );
  const toggle = (enabled: boolean) =>
    run(
      "toggle",
      () => api<Server>("companion/mcp/" + server.id, { enabled }, "PUT"),
      onChange,
    );
  const remove = () =>
    run(
      "remove",
      () => api("companion/mcp/" + server.id, undefined, "DELETE"),
      () => onRemoved(server.id),
    );

  return (
    <li className="server-card" data-enabled={server.enabled}>
      <div className="server-head">
        <div>
          <h3>{server.name}</h3>
          <p className="server-url">{server.url}</p>
        </div>
        <label className="switch">
          <input
            type="checkbox"
            role="switch"
            checked={server.enabled}
            disabled={working !== ""}
            aria-label={server.name}
            onChange={(e) => void toggle(e.target.checked)}
          />
          <span aria-hidden="true">{server.enabled ? "On" : "Off"}</span>
        </label>
      </div>
      <div className="server-facts">
        <span className="status-pill" data-status={server.status}>
          <i aria-hidden="true" />
          {statusWord[server.status]}
        </span>
        <span className="soft-pill">
          {tools.length} {tools.length === 1 ? "tool" : "tools"}
        </span>
        {server.has_auth && <span className="soft-pill">Token saved</span>}
        {server.last_checked_at && (
          <span className="server-when">
            Checked {when(server.last_checked_at)}
          </span>
        )}
      </div>
      {server.status === "error" && server.last_error && (
        <p className="form-problem">{server.last_error}</p>
      )}
      {tools.length > 0 && (
        <details className="server-tools">
          <summary>Tools found</summary>
          <ul>
            {tools.map((t) => (
              <li key={t.name}>
                <strong>{t.name}</strong>
                {t.description && <small>{t.description}</small>}
              </li>
            ))}
          </ul>
        </details>
      )}
      <div className="server-actions">
        <button
          type="button"
          disabled={working !== ""}
          onClick={() => void test()}
        >
          {working === "test" ? "Testing…" : "Test"}
          <span className="sr-only"> {server.name}</span>
        </button>
        {confirm ? (
          <>
            <button
              type="button"
              className="danger"
              disabled={working !== ""}
              onClick={() => void remove()}
            >
              Yes, remove
              <span className="sr-only"> {server.name}</span>
            </button>
            <button type="button" onClick={() => setConfirm(false)}>
              Keep
            </button>
          </>
        ) : (
          <button
            type="button"
            disabled={working !== ""}
            onClick={() => setConfirm(true)}
          >
            Remove
            <span className="sr-only"> {server.name}</span>
          </button>
        )}
      </div>
      <p className="server-note" role="status">
        {problem ? <span className="form-problem">{problem}</span> : note}
      </p>
    </li>
  );
}

function AddServer({ onAdded }: { onAdded: (server: Server) => void }) {
  const id = useId();
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [token, setToken] = useState("");
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState("");
  const [done, setDone] = useState("");

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setProblem("");
    setDone("");
    try {
      const body: Record<string, unknown> = {
        name: name.trim(),
        url: url.trim(),
      };
      if (token.trim()) body.auth_token = token.trim();
      const added = await api<Server>("companion/mcp", body);
      onAdded(added);
      setName("");
      setUrl("");
      setToken("");
      setDone("Added. Press Test to connect.");
    } catch (e) {
      setProblem(
        e instanceof Error ? problemText(e.message) : "It could not be added.",
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="settings-form add-server" onSubmit={submit}>
      <fieldset disabled={saving}>
        <legend className="settings-legend">Add an MCP server</legend>
        <div className="preset-row" role="group" aria-label="Start from">
          {presets.map((p) => (
            <button
              key={p.id}
              type="button"
              className="chip"
              onClick={() => {
                setName(p.name);
                setUrl(p.url);
                setProblem("");
                setDone("");
              }}
            >
              {p.name}
            </button>
          ))}
        </div>
        <div className="field">
          <label htmlFor={id + "-name"}>Name</label>
          <input
            id={id + "-name"}
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={80}
            required
            autoComplete="off"
          />
        </div>
        <div className="field">
          <label htmlFor={id + "-url"}>Address</label>
          <input
            id={id + "-url"}
            type="url"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://example.com/mcp"
            required
            autoComplete="off"
            spellCheck={false}
          />
        </div>
        <div className="field">
          <label htmlFor={id + "-token"}>Token (optional)</label>
          <input
            id={id + "-token"}
            type="password"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            autoComplete="off"
            spellCheck={false}
            aria-describedby={id + "-token-help"}
          />
          <small id={id + "-token-help"}>
            Stored on this machine and never shown again.
          </small>
        </div>
      </fieldset>
      <div className="button-row">
        <button
          className="primary"
          type="submit"
          disabled={saving || !name.trim() || !url.trim()}
        >
          {saving ? "Adding…" : "Add server"}
        </button>
      </div>
      <p className="form-problem" role="alert">
        {problem}
      </p>
      <p className="form-saved" role="status">
        {done}
      </p>
    </form>
  );
}

/** Free built-in sources, plus MCP servers the marmot may search with. */
export function McpSettings() {
  const { servers, setServers, loadError, load } = useServers();
  return (
    <section className="settings-block" aria-labelledby="settings-sources">
      <div className="settings-label">
        <h2 id="settings-sources">Sources and MCP servers</h2>
        <p>Where I can look things up. Results are cited as web sources.</p>
      </div>
      <div className="settings-body">
        <SourcePills />
        {!servers ? (
          loadError ? (
            <div className="load-problem" role="alert">
              <p>I couldn’t load your servers. {loadError}</p>
              <button type="button" onClick={() => void load()}>
                Try again
              </button>
            </div>
          ) : (
            <p className="quiet-note" role="status">
              Loading…
            </p>
          )
        ) : (
          <>
            {servers.length > 0 ? (
              <ul className="server-list" aria-label="Connected servers">
                {servers.map((s) => (
                  <ServerCard
                    key={s.id}
                    server={s}
                    onChange={(next) =>
                      setServers((list) =>
                        (list ?? []).map((x) => (x.id === next.id ? next : x)),
                      )
                    }
                    onRemoved={(id) =>
                      setServers((list) =>
                        (list ?? []).filter((x) => x.id !== id),
                      )
                    }
                  />
                ))}
              </ul>
            ) : (
              <p className="quiet-note">No MCP servers yet.</p>
            )}
            <AddServer
              onAdded={(added) =>
                setServers((list) => [
                  ...(list ?? []).filter((x) => x.id !== added.id),
                  added,
                ])
              }
            />
          </>
        )}
      </div>
    </section>
  );
}
