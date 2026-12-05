import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { FilePlus2, KeyRound, RefreshCcw, SquareCheckBig, SquareX } from "lucide-react";

import { listRoles, SYSTEM_ROLE, type Role } from "../api/roles";
import {
  createUser,
  listUsers,
  resetUserPassword,
  setUserActive,
  setUserRole,
  type User,
  type UserWithTemporaryPassword,
} from "../api/users";
import { useAuth } from "../auth/AuthContext";
import {
  closeActionTooltip,
  newActionTooltip,
  newAriaKeyShortcuts,
  newEntityAriaLabel,
} from "../lib/keyboardHints";
import { isMacLikeUserAgent } from "../lib/platformKeyboard";
import { TableRowIconButton } from "./TableRowIconButton";

type DialogMode = { kind: "create" } | { kind: "reset"; username: string };
type Issued = { username: string; password: string };

function statusLabel(user: User): string {
  if (user.is_system) return "System user (read-only)";
  if (!user.is_active) return "Disabled";
  if (user.must_change_password) return "Must change password";
  return "Active";
}

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function withoutPassword({ temporary_password: _, ...user }: UserWithTemporaryPassword): User {
  return user;
}

/** Configuration → Users: invite people with a Role and a generated temporary password, change their Role, disable them, or reset their password. */
export function UsersSection() {
  const auth = useAuth();
  const isMac = useMemo(() => isMacLikeUserAgent(), []);
  const [users, setUsers] = useState<User[]>([]);
  const [roles, setRoles] = useState<Role[]>([]);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [dialog, setDialog] = useState<DialogMode | null>(null);
  const [issued, setIssued] = useState<Issued | null>(null);

  const reload = useCallback(async () => {
    setLoading(true);
    setListError(null);
    try {
      const [userData, roleData] = await Promise.all([listUsers(), listRoles()]);
      setUsers(userData);
      setRoles(roleData.filter((r) => r.name !== SYSTEM_ROLE));
    } catch (err) {
      setListError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  const openCreate = useCallback(() => {
    setMessage(null);
    setIssued(null);
    setDialog({ kind: "create" });
  }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.key === "n" || e.key === "N") && (e.metaKey || e.ctrlKey) && e.shiftKey && !e.altKey) {
        e.preventDefault();
        openCreate();
      }
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [openCreate]);

  function replace(updated: User) {
    setUsers((current) => current.map((u) => (u.username === updated.username ? updated : u)));
  }

  async function toggleActive(user: User) {
    setMessage(null);
    setListError(null);
    try {
      replace(await setUserActive(user.username, !user.is_active));
      setMessage(user.is_active ? `Disabled ${user.username} and signed them out.` : `Enabled ${user.username}.`);
    } catch (err) {
      setListError(errorMessage(err));
    }
  }

  async function changeRole(user: User, roleId: number) {
    setMessage(null);
    setListError(null);
    try {
      const updated = await setUserRole(user.username, roleId);
      replace(updated);
      setMessage(`Changed ${user.username}'s Role to ${updated.role} and signed them out.`);
    } catch (err) {
      setListError(errorMessage(err));
    }
  }

  async function submitDialog(mode: DialogMode, username: string, roleId: number) {
    if (mode.kind === "create") {
      const created = await createUser(username, roleId);
      setUsers((current) => [...current, withoutPassword(created)]);
      setIssued({ username: created.username, password: created.temporary_password });
      setMessage(`Created ${created.username}.`);
    } else {
      const reset = await resetUserPassword(mode.username);
      replace(withoutPassword(reset));
      setIssued({ username: reset.username, password: reset.temporary_password });
      setMessage(`Reset the password for ${mode.username} and signed them out.`);
    }
    setDialog(null);
  }

  return (
    <section className="card journal-card-wide users-section">
      <div className="cheque-register-toolbar">
        <h2>Users</h2>
        <div className="cheque-register-actions">
          <TableRowIconButton
            aria-label="Refresh list"
            title="Refresh list"
            disabled={loading}
            onClick={() => void reload()}
          >
            <RefreshCcw size={18} strokeWidth={2} aria-hidden />
          </TableRowIconButton>
          <TableRowIconButton
            aria-label={newEntityAriaLabel("New User", isMac)}
            title={newActionTooltip(isMac)}
            aria-keyshortcuts={newAriaKeyShortcuts(isMac)}
            onClick={openCreate}
          >
            <FilePlus2 size={18} strokeWidth={2} aria-hidden />
          </TableRowIconButton>
        </div>
      </div>
      <p className="muted">
        New Users and password resets get a random temporary password that works for one sign-in, where the User
        chooses their own.
        Disabling or resetting a User signs them out everywhere. Users are never deleted.
      </p>
      {listError && (
        <p className="error-text" role="alert">
          {listError}
        </p>
      )}
      {message && (
        <p className="muted" role="status">
          {message}
        </p>
      )}
      {issued && (
        <div className="api-key-secret" role="status" aria-label="Temporary password">
          Give <strong>{issued.username}</strong> this temporary password. It works for one sign-in, where they choose
          their own, and is shown only this once.
          <code>{issued.password}</code>
          <button
            type="button"
            className="button-secondary"
            onClick={() => void navigator.clipboard?.writeText(issued.password)}
          >
            Copy
          </button>
          <button type="button" onClick={() => setIssued(null)}>
            Done
          </button>
        </div>
      )}
      <div style={{ overflowX: "auto" }}>
        <table>
          <thead>
            <tr>
              <th>Username</th>
              <th>Status</th>
              <th>Role</th>
              <th>Password changed</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {loading && users.length === 0 ? (
              <tr>
                <td colSpan={5} className="muted">
                  Loading…
                </td>
              </tr>
            ) : (
              users.map((user) => (
                <tr key={user.username} aria-label={`${user.username} ${statusLabel(user)}`}>
                  <td>{user.username}</td>
                  <td>{statusLabel(user)}</td>
                  <td>
                    {user.is_system ? (
                      user.role
                    ) : (
                      <select
                        aria-label={`Role for ${user.username}`}
                        value={user.role_id}
                        onChange={(e) => void changeRole(user, Number(e.target.value))}
                      >
                        {roles.map((r) => (
                          <option key={r.id} value={r.id}>
                            {r.name}
                          </option>
                        ))}
                      </select>
                    )}
                  </td>
                  <td>{user.password_changed_at ? new Date(user.password_changed_at).toLocaleString() : "—"}</td>
                  <td>
                    {!user.is_system && (
                      <div className="table-row-actions">
                        <TableRowIconButton
                          aria-label={`Reset password for ${user.username}`}
                          title="Reset password"
                          onClick={() => {
                            setMessage(null);
                            setIssued(null);
                            setDialog({ kind: "reset", username: user.username });
                          }}
                        >
                          <KeyRound size={18} strokeWidth={2} aria-hidden />
                        </TableRowIconButton>
                        {user.is_active ? (
                          <TableRowIconButton
                            aria-label={`Disable ${user.username}`}
                            title={
                              user.username === auth?.user.username
                                ? "You can't disable your own User."
                                : "Disable (signs them out)"
                            }
                            disabled={user.username === auth?.user.username}
                            onClick={() => void toggleActive(user)}
                          >
                            <SquareX size={18} strokeWidth={2} aria-hidden />
                          </TableRowIconButton>
                        ) : (
                          <TableRowIconButton
                            aria-label={`Enable ${user.username}`}
                            title="Enable"
                            onClick={() => void toggleActive(user)}
                          >
                            <SquareCheckBig size={18} strokeWidth={2} aria-hidden />
                          </TableRowIconButton>
                        )}
                      </div>
                    )}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
      {dialog && (
        <TemporaryPasswordDialog
          mode={dialog}
          roles={roles}
          isMac={isMac}
          onSubmit={(username, roleId) => submitDialog(dialog, username, roleId)}
          onClose={() => setDialog(null)}
        />
      )}
    </section>
  );
}

type DialogProps = {
  mode: DialogMode;
  roles: Role[];
  isMac: boolean;
  onSubmit: (username: string, roleId: number) => Promise<void>;
  onClose: () => void;
};

function TemporaryPasswordDialog({ mode, roles, isMac, onSubmit, onClose }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const [username, setUsername] = useState("");
  const [roleId, setRoleId] = useState<number | null>(
    (roles.find((r) => r.name === "Viewer") ?? roles[0])?.id ?? null,
  );
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const title = mode.kind === "create" ? "New User" : `Reset password for ${mode.username}`;

  useEffect(() => {
    const el = ref.current;
    if (el && !el.open) el.showModal();
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (mode.kind === "create" && roleId === null) {
      setError("Choose a Role.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await onSubmit(username, roleId ?? 0);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }

  return (
    <dialog ref={ref} className="cheque-dialog" aria-labelledby="user-dialog-title" onClose={onClose}>
      <form className="cheque-dialog-inner" onSubmit={(e) => void submit(e)}>
        <div className="cheque-dialog-header">
          <h2 id="user-dialog-title">{title}</h2>
          <button type="button" className="button-secondary" onClick={onClose} title={closeActionTooltip(isMac)}>
            Close
          </button>
        </div>
        <div className="cheque-form-grid">
          {mode.kind === "create" && (
            <label className="cheque-form-summary">
              Username
              <input
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                autoComplete="off"
                required
                autoFocus
              />
            </label>
          )}
          {mode.kind === "create" && (
            <label className="cheque-form-col">
              Role
              <select value={roleId ?? ""} onChange={(e) => setRoleId(Number(e.target.value))} required>
                {roles.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
        <p className="muted">
          {mode.kind === "create"
            ? "TallyBadger generates a temporary password for the new User."
            : `${mode.username} gets a new generated temporary password and is signed out everywhere.`}
        </p>
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        <div className="dialog-actions">
          <button type="button" className="button-secondary" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" disabled={busy}>
            {mode.kind === "create" ? "Create" : "Reset password"}
          </button>
        </div>
      </form>
    </dialog>
  );
}
