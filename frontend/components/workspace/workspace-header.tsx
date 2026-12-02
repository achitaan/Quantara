import type { CurrentSection } from "@/components/current-overview";
import { ThemeSwitch } from "./shared";
import { workspaceSections } from "./sections";
import { text } from "@/lib/format";
import { useWorkspace } from "./workspace-provider";

export function WorkspaceHeader({ user }: { user: string }) {
  const {
    navigate,
    activeSection,
    preferences,
    toggleTheme,
    savingTheme,
    busy,
    refreshWorkspace,
    signOut,
    health,
    papers,
  } = useWorkspace();
  return (
    <>
      <a
        className="skip-link"
        href="#workspace-content"
        onClick={(event) => {
          event.preventDefault();
          document.getElementById("workspace-content")?.focus();
        }}
      >
        Skip to content
      </a>
      <header className="current-header">
        <div className="current-top-row">
          <button
            type="button"
            className="brand current-brand"
            onClick={() => navigate("Overview")}
            aria-label="Quantara overview"
          >
            Quantara
          </button>
          <div className="current-group-nav" aria-label="Workspace groups">
            {(
              [
                ["Portfolio", "Overview", ["Overview", "Portfolio"]],
                [
                  "Research",
                  "Strategies",
                  ["Strategies", "Models", "Assistant"],
                ],
                ["Simulation", "Simulator", ["Simulator", "Paper trading"]],
                ["Markets", "Market data", ["Market data", "Signals"]],
                ["Insights", "Cash flow", ["Cash flow", "Tax research"]],
              ] as [string, CurrentSection, CurrentSection[]][]
            ).map(([name, destination, members]) => (
              <button
                type="button"
                key={name}
                aria-label={"Open " + name + " workspace"}
                aria-pressed={members.includes(activeSection)}
                onClick={() => navigate(destination)}
              >
                {name}
              </button>
            ))}
          </div>
          <button
            className="current-companion-link"
            type="button"
            aria-label="Ask Quantara"
            onClick={() => navigate("Assistant")}
          >
            <img src="/marmot/portrait.webp" alt="" width="32" height="36" />
            Ask Quantara
          </button>
          <details
            className="current-account"
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                e.currentTarget.open = false;
                e.currentTarget.querySelector("summary")?.focus();
              }
            }}
          >
            <summary aria-label="Account menu">
              <span className="avatar">{user.slice(0, 2).toUpperCase()}</span>
              <span aria-hidden="true">⌄</span>
            </summary>
            <div className="current-account-panel">
              <strong>{user}</strong>
              <small>Research account · Virtual orders only</small>
              <ThemeSwitch
                theme={preferences.theme}
                onChange={() => void toggleTheme()}
                disabled={savingTheme || busy}
              />
              <button
                type="button"
                disabled={busy}
                onClick={() => void refreshWorkspace()}
              >
                ↻ Refresh
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void signOut()}
              >
                Sign out
              </button>
              <div className="model-status">
                <i className={health.model_ready ? "online" : ""} />
                <div>
                  <strong>Local intelligence</strong>
                  <small>
                    {health.model_ready
                      ? text(health.model)
                      : "Model offline · calculations ready"}
                  </small>
                </div>
              </div>
            </div>
          </details>
        </div>
        <nav aria-label="Workspace" className="current-tool-nav">
          {workspaceSections.map((s) => (
            <button
              type="button"
              key={s}
              aria-label={
                s === "Assistant" ? "Assistant · Quantara conversation" : s
              }
              aria-current={activeSection === s ? "page" : undefined}
              className={activeSection === s ? "selected" : ""}
              onClick={() => navigate(s)}
            >
              {s}
              {s === "Paper trading" &&
                papers.some((p) => p.status === "running") && (
                  <span
                    className="current-running"
                    aria-label="Running accounts"
                  >
                    {" "}
                    · Running
                  </span>
                )}
            </button>
          ))}
        </nav>
      </header>
    </>
  );
}
