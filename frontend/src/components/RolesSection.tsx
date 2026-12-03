import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Eye, FilePlus2, Pencil, RefreshCcw, Trash2 } from "lucide-react";

import {
  createRole,
  deleteRole,
  listPermissions,
  listRoles,
  updateRole,
  type Permission,
  type Role,
} from "../api/roles";
import { closeActionTooltip } from "../lib/keyboardHints";
import { isMacLikeUserAgent } from "../lib/platformKeyboard";
import { TableRowIconButton } from "./TableRowIconButton";

type DialogMode = { kind: "create" } | { kind: "edit"; role: Role } | { kind: "view"; role: Role };

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** Configuration → Roles: create and edit custom Roles by ticking Permissions; built-in Roles are read-only. */
export function RolesSection() {
  const isMac = useMemo(() => isMacLikeUserAgent(), []);
  const [roles, setRoles] = useState<Role[]>([]);
  const [permissions, setPermissions] = useState<Permission[]>([]);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [dialog, setDialog] = useState<DialogMode | null>(null);

  const reload = useCallback(async () => {
    setLoading(true);
    setListError(null);
    try {
      const [roleData, permissionData] = await Promise.all([listRoles(), listPermissions()]);
      setRoles(roleData);
      setPermissions(permissionData);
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
    setDialog({ kind: "create" });
  }, []);

  async function remove(role: Role) {
    setMessage(null);
    setListError(null);
    try {
      await deleteRole(role.id);
      setRoles((current) => current.filter((r) => r.id !== role.id));
      setMessage(`Deleted Role ${role.name}.`);
    } catch (err) {
      setListError(errorMessage(err));
    }
  }

  async function submitDialog(mode: DialogMode, name: string, granted: string[]) {
    if (mode.kind === "create") {
      const created = await createRole(name, granted);
      setRoles((current) => [...current, created]);
      setMessage(`Created Role ${created.name}.`);
    } else if (mode.kind === "edit") {
      const updated = await updateRole(mode.role.id, name, granted);
      setRoles((current) => current.map((r) => (r.id === updated.id ? updated : r)));
      setMessage(`Saved Role ${updated.name}. Its Users have the new Permissions from their next request.`);
    }
    setDialog(null);
  }

  return (
    <section className="card journal-card-wide roles-section">
      <div className="cheque-register-toolbar">
        <h2>Roles</h2>
        <div className="cheque-register-actions">
          <TableRowIconButton
            aria-label="Refresh Roles"
            title="Refresh list"
            disabled={loading}
            onClick={() => void reload()}
          >
            <RefreshCcw size={18} strokeWidth={2} aria-hidden />
          </TableRowIconButton>
          <TableRowIconButton
            aria-label="New Role"
            title="New Role"
            disabled={permissions.length === 0}
            onClick={openCreate}
          >
            <FilePlus2 size={18} strokeWidth={2} aria-hidden />
          </TableRowIconButton>
        </div>
      </div>
      <p className="muted">
        A Role is a set of Permissions; each User has one. Built-in Roles can&apos;t be changed. A Role still
        assigned to a User can&apos;t be deleted.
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
      <div style={{ overflowX: "auto" }}>
        <table>
          <thead>
            <tr>
              <th>Role</th>
              <th>Permissions</th>
              <th>Users</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {loading && roles.length === 0 ? (
              <tr>
                <td colSpan={4} className="muted">
                  Loading…
                </td>
              </tr>
            ) : (
              roles.map((role) => (
                <tr key={role.id} aria-label={role.name}>
                  <td>
                    {role.name}
                    {role.is_builtin && <span className="muted"> (built-in)</span>}
                  </td>
                  <td>{role.permissions.length === permissions.length && permissions.length > 0
                    ? "All"
                    : role.permissions.length}</td>
                  <td>{role.users.length > 0 ? role.users.join(", ") : "—"}</td>
                  <td>
                    <div className="table-row-actions">
                      {role.is_builtin ? (
                        <TableRowIconButton
                          aria-label={`View ${role.name}`}
                          title="View"
                          onClick={() => setDialog({ kind: "view", role })}
                        >
                          <Eye size={18} strokeWidth={2} aria-hidden />
                        </TableRowIconButton>
                      ) : (
                        <>
                          <TableRowIconButton
                            aria-label={`Edit ${role.name}`}
                            title="Edit"
                            onClick={() => {
                              setMessage(null);
                              setDialog({ kind: "edit", role });
                            }}
                          >
                            <Pencil size={18} strokeWidth={2} aria-hidden />
                          </TableRowIconButton>
                          <TableRowIconButton
                            aria-label={`Delete ${role.name}`}
                            title="Delete"
                            onClick={() => void remove(role)}
                          >
                            <Trash2 size={18} strokeWidth={2} aria-hidden />
                          </TableRowIconButton>
                        </>
                      )}
                    </div>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
      {dialog && (
        <RoleDialog
          mode={dialog}
          permissions={permissions}
          isMac={isMac}
          onSubmit={(name, granted) => submitDialog(dialog, name, granted)}
          onClose={() => setDialog(null)}
        />
      )}
    </section>
  );
}

type DialogProps = {
  mode: DialogMode;
  permissions: Permission[];
  isMac: boolean;
  onSubmit: (name: string, granted: string[]) => Promise<void>;
  onClose: () => void;
};

function RoleDialog({ mode, permissions, isMac, onSubmit, onClose }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const initial = mode.kind === "create" ? null : mode.role;
  const readOnly = mode.kind === "view";
  const [name, setName] = useState(initial?.name ?? "");
  const [granted, setGranted] = useState<Set<string>>(new Set(initial?.permissions ?? []));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const title = mode.kind === "create" ? "New Role" : mode.kind === "edit" ? `Edit Role ${mode.role.name}` : mode.role.name;

  const resources = useMemo(() => {
    const grouped = new Map<string, Permission[]>();
    for (const p of permissions) grouped.set(p.resource, [...(grouped.get(p.resource) ?? []), p]);
    return [...grouped.entries()];
  }, [permissions]);

  useEffect(() => {
    const el = ref.current;
    if (el && !el.open) el.showModal();
  }, []);

  function toggle(permission: string) {
    setGranted((current) => {
      const next = new Set(current);
      if (next.has(permission)) next.delete(permission);
      else next.add(permission);
      return next;
    });
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (readOnly) return;
    setBusy(true);
    setError(null);
    try {
      await onSubmit(name, permissions.map((p) => p.name).filter((p) => granted.has(p)));
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }

  return (
    <dialog
      ref={ref}
      className="cheque-dialog"
      aria-labelledby="role-dialog-title"
      onClose={onClose}
      onKeyDown={(e) => {
        if ((e.key === "s" || e.key === "S") && (e.ctrlKey || e.metaKey) && !e.shiftKey && !readOnly) {
          e.preventDefault();
          formRef.current?.requestSubmit();
        }
      }}
    >
      <form ref={formRef} className="cheque-dialog-inner" onSubmit={(e) => void submit(e)}>
        <div className="cheque-dialog-header">
          <h2 id="role-dialog-title">{title}</h2>
          <button type="button" className="button-secondary" onClick={onClose} title={closeActionTooltip(isMac)}>
            Close
          </button>
        </div>
        {!readOnly && (
          <label className="cheque-form-summary">
            Name
            <input value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" required autoFocus />
          </label>
        )}
        <fieldset className="role-permissions" disabled={readOnly}>
          <legend>Permissions</legend>
          {resources.map(([resource, actions]) => (
            <div key={resource} className="role-permission-row">
              <span className="role-permission-resource">{resource}</span>
              {actions.map((p) => (
                <label key={p.name} className="role-permission-action">
                  <input
                    type="checkbox"
                    aria-label={p.name}
                    checked={granted.has(p.name)}
                    onChange={() => toggle(p.name)}
                  />
                  {p.action}
                </label>
              ))}
            </div>
          ))}
        </fieldset>
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        <div className="dialog-actions">
          <button type="button" className="button-secondary" onClick={onClose}>
            {readOnly ? "Close" : "Cancel"}
          </button>
          {!readOnly && (
            <button type="submit" disabled={busy}>
              {mode.kind === "create" ? "Create" : "Save"}
            </button>
          )}
        </div>
      </form>
    </dialog>
  );
}
