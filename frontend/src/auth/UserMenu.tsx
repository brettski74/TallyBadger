import { useState } from "react";

import { signOut } from "../api/auth";
import { useAuth } from "./AuthContext";
import { ChangePasswordForm } from "./ChangePasswordForm";

/** The signed-in User's name with Change password and Sign out. */
export function UserMenu() {
  const auth = useAuth();
  const [open, setOpen] = useState(false);
  const [changing, setChanging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!auth) return null;

  async function doSignOut() {
    try {
      await signOut();
      auth?.onSignedOut();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <div className="user-menu">
      <button type="button" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)}>
        {auth.user.username}
      </button>
      {open && (
        <div className="user-menu-items" role="menu">
          <button type="button" role="menuitem" onClick={() => { setChanging(true); setOpen(false); }}>
            Change password
          </button>
          <button type="button" role="menuitem" onClick={doSignOut}>
            Sign out
          </button>
        </div>
      )}
      {error && <p className="auth-error" role="alert">{error}</p>}
      {changing && (
        <div className="user-menu-dialog" role="dialog" aria-label="Change password">
          <ChangePasswordForm
            onChanged={(user) => { auth.onPasswordChanged(user); setChanging(false); }}
            onCancel={() => setChanging(false)}
          />
        </div>
      )}
    </div>
  );
}
