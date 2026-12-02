"use client";
import { Conversation } from "@/components/workspace/conversation";
import { Overview } from "@/components/workspace/overview";
import { OpeningWorkspace, SignIn } from "@/components/workspace/sign-in";
import { WorkspaceHeader } from "@/components/workspace/workspace-header";
import {
  WorkspaceProvider,
  useWorkspace,
} from "@/components/workspace/workspace-provider";

function WorkspaceView() {
  const { checking, user, conversation, error, setError } = useWorkspace();
  if (checking) return <OpeningWorkspace />;
  if (!user) return <SignIn />;
  return (
    <div
      className={"current-shell" + (conversation ? " conversation-shell" : "")}
    >
      <WorkspaceHeader user={user} />
      <main
        className={conversation ? "current-main field-main" : "current-main"}
        id="workspace-content"
        tabIndex={-1}
      >
        {error && (
          <div className="error global-error" role="alert">
            {error}
            <button onClick={() => setError("")} aria-label="Dismiss error">
              ×
            </button>
          </div>
        )}
        {!conversation && <Overview />}
        <Conversation user={user} />
      </main>
    </div>
  );
}

export default function Workspace() {
  return (
    <WorkspaceProvider>
      <WorkspaceView />
    </WorkspaceProvider>
  );
}
