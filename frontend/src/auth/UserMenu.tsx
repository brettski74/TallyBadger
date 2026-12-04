import { useEffect, useRef, useState } from "react";

import { signOut } from "../api/auth";
import { useAuth } from "./AuthContext";
import { ChangePasswordForm } from "./ChangePasswordForm";

type Props = {
  /** Shows the My API keys page. */
  onOpenApiKeys?: () => void;
};

/** The signed-in User's name with Change password, My API keys (with api-keys:create) and Sign out. */
export function UserMenu({ onOpenApiKeys }: Props) {
  const auth = useAuth();
  const [open, setOpen] = useState(false);
  const [changing, setChanging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    function closeOutside(event: MouseEvent) {
      if (!menuRef.current?.contains(event.target as Node)) setOpen(false);
    }
    function closeOnEscape(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", closeOutside);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("mousedown", closeOutside);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [open]);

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
    <div className="user-menu" ref={menuRef}>
      <button type="button" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)}>
        {auth.user.username}
      </button>
      {open && (
        <div className="user-menu-items" role="menu">
          <button type="button" role="menuitem" onClick={() => { setChanging(true); setOpen(false); }}>
            Change password
          </button>
          {onOpenApiKeys && auth.user.permissions.includes("api-keys:create") && (
            <button type="button" role="menuitem" onClick={() => { onOpenApiKeys(); setOpen(false); }}>
              My API keys
            </button>
          )}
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
