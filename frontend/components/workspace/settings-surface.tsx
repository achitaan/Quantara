"use client";
import { FieldTools } from "@/components/field-tools";
import { MarmotAvatar } from "@/components/marmot-avatar";
import { ProactiveSettings } from "./companion-settings";
import { McpSettings } from "./mcp-settings";
import { MonitorsSettings } from "./monitors-settings";
import { text } from "@/lib/format";
import { useSurfaceFocus } from "./use-surface-focus";
import { useWorkspace } from "./workspace-provider";

/**
 * Settings are a list of soft cards. A new group of settings is one more
 * `<section>` here, or its own surface in `lib/surfaces.ts`. The marmot's
 * proactive behaviour (how often, routines, quiet hours) is in
 * `companion-settings.tsx`.
 */
export function SettingsSurface() {
  const {
    user,
    preferences,
    toggleTheme,
    savingTheme,
    busy,
    refreshWorkspace,
    signOut,
    health,
  } = useWorkspace();
  const title = useSurfaceFocus<HTMLHeadingElement>();
  const online = Boolean(health.model_ready);
  return (
    <div className="settings-surface">
      <header className="surface-head">
        <h1 ref={title} tabIndex={-1}>
          Settings
        </h1>
      </header>

      <ProactiveSettings />

      <section className="settings-block" aria-labelledby="settings-watches">
        <div className="settings-label">
          <h2 id="settings-watches">Market watches</h2>
        </div>
        <div className="settings-body">
          <FieldTools mode="Market watches" />
        </div>
      </section>

      <MonitorsSettings />

      <section className="settings-block" aria-labelledby="settings-memory">
        <div className="settings-label">
          <h2 id="settings-memory">Memory</h2>
        </div>
        <div className="settings-body">
          <FieldTools mode="Memory" />
        </div>
      </section>

      <McpSettings />

      <section className="settings-block" aria-labelledby="settings-appearance">
        <div className="settings-label">
          <h2 id="settings-appearance">Appearance</h2>
        </div>
        <div className="settings-body">
          <fieldset className="segmented" disabled={savingTheme || busy}>
            <legend className="sr-only">Theme</legend>
            {(["light", "dark"] as const).map((value) => (
              <label key={value}>
                <input
                  type="radio"
                  name="theme"
                  value={value}
                  checked={preferences.theme === value}
                  onChange={() => {
                    if (preferences.theme !== value) void toggleTheme();
                  }}
                />
                <span>{value === "light" ? "Light" : "Dark"}</span>
              </label>
            ))}
          </fieldset>
        </div>
      </section>

      <section className="settings-block" aria-labelledby="settings-account">
        <div className="settings-label">
          <h2 id="settings-account">Account</h2>
        </div>
        <div className="settings-body">
          <div className="account-line">
            <span className="avatar">{user?.slice(0, 2).toUpperCase()}</span>
            <strong>{user}</strong>
          </div>
          <div className="button-row">
            <button
              type="button"
              disabled={busy}
              onClick={() => void refreshWorkspace()}
            >
              Reload data
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void signOut()}
            >
              Sign out
            </button>
          </div>
        </div>
      </section>

      <section className="settings-block" aria-labelledby="settings-model">
        <div className="settings-label">
          <h2 id="settings-model">Local model</h2>
        </div>
        <div className="settings-body">
          <div className="model-line">
            <MarmotAvatar size="sm" />
            <p>
              <strong>{online ? "Ready" : "Offline"}</strong>
              <small>
                {online ? text(health.model) : "Calculations still work."}
              </small>
            </p>
          </div>
        </div>
      </section>
    </div>
  );
}
