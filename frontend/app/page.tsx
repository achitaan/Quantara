"use client";
import { OpeningWorkspace, SignIn } from "@/components/workspace/sign-in";
import { Shell } from "@/components/workspace/shell";
import {
  WorkspaceProvider,
  useWorkspace,
} from "@/components/workspace/workspace-provider";

function WorkspaceView() {
  const { checking, user } = useWorkspace();
  if (checking) return <OpeningWorkspace />;
  if (!user) return <SignIn />;
  return <Shell user={user} />;
}

export default function Workspace() {
  return (
    <WorkspaceProvider>
      <WorkspaceView />
    </WorkspaceProvider>
  );
}
