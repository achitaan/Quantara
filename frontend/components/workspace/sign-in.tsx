import { Marmot } from "@/components/marmot";
import { MarmotAvatar } from "@/components/marmot-avatar";
import { Field, ThemeSwitch } from "./shared";
import { useWorkspace } from "./workspace-provider";

export function OpeningWorkspace() {
  return (
    <main className="login opening">
      <MarmotAvatar size="lg" working />
      <div className="brand">
        <span>Quantara</span>
      </div>
      <p role="status">Opening…</p>
    </main>
  );
}

export function SignIn() {
  const { preferences, toggleTheme, signIn, error, busy } = useWorkspace();
  return (
    <main className="login">
      <div className="login-theme">
        <ThemeSwitch
          theme={preferences.theme}
          onChange={() => void toggleTheme()}
        />
      </div>
      <div className="login-art">
        <div className="login-marmot">
          <Marmot pose="Welcome" size="stage" gaze="pointer" />
        </div>
      </div>
      <div className="login-card">
        <div className="brand">
          <MarmotAvatar size="md" />
          <span>Quantara</span>
        </div>
        <h1>Welcome back.</h1>
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            const data = new FormData(e.currentTarget);
            await signIn(data);
          }}
        >
          <Field name="username" title="Username" value="demo" />
          <Field name="password" title="Password" type="password" value="" />
          {error && (
            <p role="alert" className="error">
              {error}
            </p>
          )}
          <button disabled={busy} className="primary">
            {busy ? "Signing in…" : "Enter workspace →"}
          </button>
        </form>
        <small>Credentials are in your .env file.</small>
      </div>
    </main>
  );
}
