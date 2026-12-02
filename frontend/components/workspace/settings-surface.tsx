"use client";
import { FieldTools } from "@/components/field-tools";
import { MarmotAvatar } from "@/components/marmot-avatar";
import { ProactiveSettings } from "./companion-settings";
import { text } from "@/lib/format";
import { useSurfaceFocus } from "./use-surface-focus";
import { useWorkspace } from "./workspace-provider";

/**
 * Settings are a list of ruled sections. A new group of settings is one more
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
        <p className="eyebrow">SETTINGS</p>
        <h1 ref={title} tabIndex={-1}>
          How I work with you.
        </h1>
        <p className="today-lead">
          How often I reach out, my routines, watches, memory, appearance and
          your account.
        </p>
      </header>

      <ProactiveSettings />

      <section className="settings-block" aria-labelledby="settings-watches">
        <div className="settings-label">
          <h2 id="settings-watches">Market watches</h2>
          <p>
            Price moves I watch for. Alerts and the closing brief arrive on
            Today.
          </p>
        </div>
        <div className="settings-body">
          <FieldTools mode="Market watches" />
        </div>
      </section>

      <section className="settings-block" aria-labelledby="settings-memory">
        <div className="settings-label">
          <h2 id="settings-memory">Memory</h2>
          <p>Preferences I keep and use in future research.</p>
        </div>
        <div className="settings-body">
          <FieldTools mode="Memory" />
        </div>
      </section>

      <section className="settings-block" aria-labelledby="settings-appearance">
        <div className="settings-label">
          <h2 id="settings-appearance">Appearance</h2>
          <p>Saved to your account and to this device.</p>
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
          <p>Research account · Virtual orders only</p>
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
              Reload workspace data
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void signOut()}
            >
              Sign out of this device
            </button>
          </div>
        </div>
      </section>

      <section className="settings-block" aria-labelledby="settings-model">
        <div className="settings-label">
          <h2 id="settings-model">Local model</h2>
          <p>Explains recorded results. The numbers come from Python.</p>
        </div>
        <div className="settings-body">
          <div className="model-line">
            <MarmotAvatar size="sm" />
            <p>
              <strong>{online ? "Ready" : "Offline"}</strong>
              <small>
                {online
                  ? text(health.model)
                  : "Calculations and recorded research still work."}
              </small>
            </p>
          </div>
        </div>
      </section>
    </div>
  );
}
