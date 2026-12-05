"use client";
import type { ReactNode } from "react";
import type { Surface } from "@/lib/surfaces";
import { ArrivalNotice } from "./arrival-notice";
import { AskBar } from "./ask-bar";
import { BotSurface } from "./bot-surface";
import { MarmotAvatar } from "@/components/marmot-avatar";
import { MascotProvider } from "./mascot-context";
import { PortfolioSurface } from "./portfolio-surface";
import { Rail } from "./rail";
import { SettingsSurface } from "./settings-surface";
import { Today } from "./today";
import { ToolsSurface } from "./tools-surface";
import { ToolView } from "./tool-view";
import { useHomeScreen } from "./use-briefing";
import { useWorkspace } from "./workspace-provider";

/** One component per surface in `lib/surfaces.ts`. */
const views: Record<Surface, () => ReactNode> = {
  today: () => <Today />,
  bot: () => <BotSurface />,
  portfolio: () => <PortfolioSurface />,
  tools: () => <ToolsHome />,
  settings: () => <SettingsSurface />,
};

function ToolsHome() {
  const { section } = useWorkspace();
  return section ? <ToolView /> : <ToolsSurface />;
}

export function Shell({ user }: { user: string }) {
  const { surface, error, setError } = useWorkspace();
  const home = useHomeScreen();
  return (
    <MascotProvider>
      <div className={"app surface-" + surface}>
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
        <Rail user={user} />
        <div className="app-column">
          <main className="app-main" id="workspace-content" tabIndex={-1}>
            {error && (
              <div className="error global-error" role="alert">
                <MarmotAvatar size="sm" />
                <span>{error}</span>
                <button onClick={() => setError("")} aria-label="Dismiss error">
                  ×
                </button>
              </div>
            )}
            {views[surface]()}
          </main>
          <ArrivalNotice />
          {!home && <AskBar />}
        </div>
      </div>
    </MascotProvider>
  );
}
