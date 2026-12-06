import { FormEvent, ReactNode, useEffect, useState } from "react";

import { getSession, signIn, type Identity, type SessionState } from "../api/auth";
import { onUnauthorized } from "../api/http";
import sticker from "../assets/branding/TallyBadgerHuge-transparent.png";
import { AuthContext } from "./AuthContext";
import { ChangePasswordForm } from "./ChangePasswordForm";
import { goToLogin, returnFromLogin } from "./returnPath";

type GateState = { kind: "loading" } | { kind: "error"; message: string } | SessionState;

function AuthPage({ title, children }: { title: string; children: ReactNode }) {
  return (
    <main className="auth-page">
      <img className="auth-sticker" src={sticker} alt="TallyBadger" />
      <h2>{title}</h2>
      {children}
    </main>
  );
}

function LoginPage({ onSignedIn }: { onSignedIn: (user: Identity) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onSignedIn(await signIn(username, password));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  }

  return (
    <AuthPage title="Sign in">
      <form className="auth-form" onSubmit={submit}>
        <label>
          Username
          <input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required />
        </label>
        <label>
          Password
          <input type="password" autoComplete="current-password" value={password}
            onChange={(e) => setPassword(e.target.value)} required />
        </label>
        {error && <p className="auth-error" role="alert">{error}</p>}
        <div className="auth-actions">
          <button type="submit" disabled={busy}>Sign in</button>
        </div>
      </form>
    </AuthPage>
  );
}

/** Shows sign-in, the forced password change or the no-admin page until a User is signed in. */
export function AuthGate({ children }: { children: ReactNode }) {
  const [state, setState] = useState<GateState>({ kind: "loading" });

  useEffect(() => {
    let active = true;
    getSession().then(
      (session) => {
        if (!active) return;
        if (session.kind === "signedOut") goToLogin();
        setState(session);
      },
      (err: unknown) => {
        if (active) setState({ kind: "error", message: err instanceof Error ? err.message : String(err) });
      },
    );
    const stop = onUnauthorized(() => {
      goToLogin();
      setState({ kind: "signedOut", usersExist: true });
    });
    return () => {
      active = false;
      stop();
    };
  }, []);

  const signedIn = (user: Identity) => {
    returnFromLogin();
    setState({ kind: "signedIn", user });
  };

  if (state.kind === "loading") return null;
  if (state.kind === "error") {
    return (
      <AuthPage title="Cannot reach TallyBadger">
        <p className="auth-error" role="alert">{state.message}</p>
      </AuthPage>
    );
  }
  if (state.kind === "signedOut") {
    if (!state.usersExist) {
      return (
        <AuthPage title="No admin yet">
          <p>
            Run <code>tbad create-admin</code>
          </p>
        </AuthPage>
      );
    }
    return <LoginPage onSignedIn={signedIn} />;
  }
  if (state.user.must_change_password) {
    return (
      <AuthPage title="Choose a new password">
        <p>You signed in with a temporary password, which works only once. Choose your own to continue.</p>
        <ChangePasswordForm forced onChanged={(user) => setState({ kind: "signedIn", user })} />
      </AuthPage>
    );
  }
  return (
    <AuthContext.Provider
      value={{
        user: state.user,
        onSignedOut: () => {
          window.history.replaceState(null, "", "#login");
          setState({ kind: "signedOut", usersExist: true });
        },
        onPasswordChanged: (user) => setState({ kind: "signedIn", user }),
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}
