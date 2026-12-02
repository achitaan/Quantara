"use client";
import { useEffect, useRef, type ReactNode } from "react";
import { Marmot } from "@/components/marmot";
import { addressFor, surfaces, type Surface } from "@/lib/surfaces";
import { text } from "@/lib/format";
import { ThemeSwitch } from "./shared";
import { useMascot } from "./mascot-context";
import { useWorkspace } from "./workspace-provider";

const icons: Record<Surface, ReactNode> = {
  today: (
    <>
      <circle cx="12" cy="12" r="3.6" />
      <path d="M12 3.5v2M12 18.5v2M3.5 12h2M18.5 12h2M6 6l1.4 1.4M16.6 16.6 18 18M6 18l1.4-1.4M16.6 7.4 18 6" />
    </>
  ),
  portfolio: (
    <>
      <path d="M12 3.5a8.5 8.5 0 1 0 8.5 8.5H12Z" />
      <path d="M15 3.9a8.5 8.5 0 0 1 5.1 5.1H15Z" />
    </>
  ),
  tools: (
    <>
      <rect x="4" y="4" width="6.5" height="6.5" rx="1.2" />
      <rect x="13.5" y="4" width="6.5" height="6.5" rx="1.2" />
      <rect x="4" y="13.5" width="6.5" height="6.5" rx="1.2" />
      <path d="M16.75 13.5v6.5M13.5 16.75H20" />
    </>
  ),
  settings: (
    <>
      <path d="M4 7h9M17 7h3M4 17h3M11 17h9" />
      <circle cx="15" cy="7" r="2" />
      <circle cx="9" cy="17" r="2" />
    </>
  ),
};

/** The marmot and, in words, what it is doing. */
function MascotCard() {
  const { pose, status, reason } = useMascot();
  return (
    <div className="mascot-card" data-reason={reason}>
      <div className="mascot-stage" aria-hidden="true">
        <Marmot pose={pose} size="nav" />
      </div>
      <div className="mascot-words">
        <p className="eyebrow">QUANTARA</p>
        <p
          className="mascot-status"
          role="status"
          aria-live={
            ["research", "presenting", "alert"].includes(reason)
              ? "polite"
              : "off"
          }
        >
          {status}
        </p>
      </div>
    </div>
  );
}

function Account({ user }: { user: string }) {
  const {
    preferences,
    toggleTheme,
    savingTheme,
    busy,
    refreshWorkspace,
    signOut,
    health,
  } = useWorkspace();
  const menu = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    const close = (event: PointerEvent) => {
      if (menu.current?.open && !menu.current.contains(event.target as Node))
        menu.current.open = false;
    };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, []);
  const ready = Boolean(health.model_ready);
  return (
    <details
      className="rail-account"
      ref={menu}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.currentTarget.open = false;
          e.currentTarget.querySelector("summary")?.focus();
        }
      }}
    >
      <summary aria-label="Account menu">
        <span className="avatar">{user.slice(0, 2).toUpperCase()}</span>
        <span className="account-name">
          <strong>{user}</strong>
          <small>Virtual orders only</small>
        </span>
        <span aria-hidden="true" className="chevron">
          ⌄
        </span>
      </summary>
      <div className="rail-account-panel">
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
        <button type="button" disabled={busy} onClick={() => void signOut()}>
          Sign out
        </button>
        <div className="model-status in-menu">
          <i className={ready ? "online" : ""} />
          <div>
            <strong>Local intelligence</strong>
            <small>
              {ready
                ? text(health.model)
                : "Model offline · calculations ready"}
            </small>
          </div>
        </div>
      </div>
    </details>
  );
}

/**
 * The left rail on a wide screen: brand, the marmot, navigation, account and
 * model status. On a phone the same pieces regroup (top bar and bottom tab
 * bar) through CSS alone, so there is only one navigation landmark.
 */
export function Rail({ user }: { user: string }) {
  const { surface, navigate, jobsLive, arrivals, health } = useWorkspace();
  const toolRunning = jobsLive.some(
    (j) =>
      (j.status === "queued" || j.status === "running") &&
      j.operation !== "chat" &&
      j.operation !== "paper_poll",
  );
  const ready = Boolean(health.model_ready);
  return (
    <>
      <header className="rail-head">
        <a
          className="brand-mark"
          href={addressFor("today")}
          aria-label="Quantara home"
          onClick={(event) => {
            event.preventDefault();
            navigate("today");
          }}
        >
          Quantara
        </a>
        <MascotCard />
      </header>
      <nav className="rail-nav" aria-label="Workspace">
        <ul>
          {surfaces.map((s) => {
            const current = surface === s.id;
            return (
              <li key={s.id}>
                <a
                  href={addressFor(s.id)}
                  aria-current={current ? "page" : undefined}
                  onClick={(event) => {
                    if (
                      event.button !== 0 ||
                      event.metaKey ||
                      event.ctrlKey ||
                      event.shiftKey
                    )
                      return;
                    event.preventDefault();
                    navigate(s.id);
                  }}
                >
                  <svg
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.6"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    {icons[s.id]}
                  </svg>
                  <span className="nav-label">{s.label}</span>
                  {s.id === "today" && arrivals.unseen > 0 && (
                    <span className="nav-badge">
                      {arrivals.unseen}
                      <span className="sr-only"> new</span>
                    </span>
                  )}
                  {s.id === "tools" && toolRunning && (
                    <span className="nav-badge pulse">
                      <span className="sr-only">A tool is running</span>
                    </span>
                  )}
                </a>
              </li>
            );
          })}
        </ul>
      </nav>
      <div className="rail-foot">
        <div className="model-status">
          <i className={ready ? "online" : ""} />
          <div>
            <strong>Local intelligence</strong>
            <small>
              {ready
                ? text(health.model)
                : "Model offline · calculations ready"}
            </small>
          </div>
        </div>
        <Account user={user} />
      </div>
    </>
  );
}
