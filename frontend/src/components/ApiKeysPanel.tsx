import { FormEvent, useCallback, useEffect, useState } from "react";

import QRCode from "qrcode";

import { getApiBase } from "../api/baseUrl";
import { createApiKey, listApiKeys, revokeApiKey, type ApiKey, type CreatedApiKey } from "../api/apiKeys";

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function when(value: string | null): string {
  return value ? new Date(value).toLocaleString() : "—";
}

function statusLabel(key: ApiKey): string {
  if (key.revoked_at) return `Revoked ${when(key.revoked_at)}`;
  if (key.expires_at && new Date(key.expires_at) <= new Date()) return "Expired";
  if (key.is_system) return "System key (read-only)";
  return "Active";
}

/** What a phone needs and no more: upload Captures and read the pickers' Accounts and Parties. */
const PHONE_PRESET = ["captures:create", "accounts:read", "parties:read"];

/** Pairing payload the Capture app scans: Instance URL, the key's secret and the certificate it pins. */
function pairingPayload(key: CreatedApiKey): string {
  return JSON.stringify({
    v: 1,
    url: getApiBase() || window.location.origin,
    key: key.secret,
    sha256: key.certificate_sha256,
  });
}

function PairingQr({ payload }: { payload: string }) {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    void QRCode.toString(payload, { type: "svg", margin: 2, errorCorrectionLevel: "M" }).then((svg) => {
      if (live) setSrc(`data:image/svg+xml;utf8,${encodeURIComponent(svg)}`);
    });
    return () => {
      live = false;
    };
  }, [payload]);
  return src ? <img className="api-key-qr" src={src} alt="Pairing QR code" width={240} height={240} /> : null;
}

type Props = {
  /** Everyone's keys (administrators) instead of your own. */
  all?: boolean;
  /** Permissions a new key may carry: the signed-in User's Role. Omit to hide creation. */
  grantable?: string[];
};

/** A list of API keys with Revoke, and (for your own keys) a form that creates one and shows its secret once. */
export function ApiKeysPanel({ all = false, grantable }: Props) {
  const [keys, setKeys] = useState<ApiKey[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState<CreatedApiKey | null>(null);

  const reload = useCallback(async () => {
    try {
      setKeys(await listApiKeys(all));
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    }
  }, [all]);

  useEffect(() => {
    void reload();
  }, [reload]);

  async function revoke(key: ApiKey) {
    if (!window.confirm(`Revoke API key ${key.name} of ${key.username}? Programs using it stop working at once.`)) return;
    try {
      await revokeApiKey(key.id);
      await reload();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <div className="api-keys-panel">
      {error && <p className="error-text" role="alert">{error}</p>}
      {created && (
        <div className="api-key-secret" role="status" aria-label="New API key secret">
          <p>
            Copy the secret for <strong>{created.name}</strong> now. It is shown only this once and can't be
            retrieved later.
          </p>
          <code>{created.secret}</code>
          {created.permissions.includes("captures:create") && (
            created.certificate_sha256 ? (
              <>
                <p>Scan this with the Capture app to pair the phone. It carries the secret, so don't share a screenshot.</p>
                <PairingQr payload={pairingPayload(created)} />
              </>
            ) : (
              <p className="muted">
                No pairing QR: this Instance serves no certificate to pin (it is behind a proxy or running without
                TLS), so the Capture app can't pin one.
              </p>
            )
          )}
          <div className="cheque-register-actions">
            <button type="button" className="button-secondary" onClick={() => void navigator.clipboard?.writeText(created.secret)}>
              Copy
            </button>
            <button type="button" onClick={() => setCreated(null)}>Done</button>
          </div>
        </div>
      )}
      {grantable && !created && (
        <CreateApiKeyForm grantable={grantable} onCreated={(key) => { setCreated(key); void reload(); }} />
      )}
      <table>
        <thead>
          <tr>
            <th>Name</th>
            {all && <th>User</th>}
            <th>Permissions</th>
            <th>Created</th>
            <th>Last used</th>
            <th>Expires</th>
            <th>Status</th>
            <th aria-label="Actions" />
          </tr>
        </thead>
        <tbody>
          {keys.length === 0 && (
            <tr>
              <td colSpan={all ? 8 : 7} className="muted">No API keys.</td>
            </tr>
          )}
          {keys.map((key) => (
            <tr key={key.id}>
              <td>{key.name}</td>
              {all && <td>{key.username}</td>}
              <td>{key.permissions.join(", ")}</td>
              <td>{when(key.created_at)}</td>
              <td>{when(key.last_used_at)}</td>
              <td>{key.expires_at ? when(key.expires_at) : "Never"}</td>
              <td>{statusLabel(key)}</td>
              <td>
                {!key.is_system && !key.revoked_at && (
                  <button type="button" className="button-secondary" aria-label={`Revoke ${key.name}`} onClick={() => void revoke(key)}>
                    Revoke
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function CreateApiKeyForm({ grantable, onCreated }: { grantable: string[]; onCreated: (key: CreatedApiKey) => void }) {
  const [name, setName] = useState("");
  const [expires, setExpires] = useState("");
  const [chosen, setChosen] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);

  function toggle(permission: string) {
    setChosen((now) => (now.includes(permission) ? now.filter((p) => p !== permission) : [...now, permission]));
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    try {
      const expiresAt = expires ? new Date(`${expires}T23:59:59`).toISOString() : null;
      onCreated(await createApiKey(name, chosen, expiresAt));
      setName("");
      setExpires("");
      setChosen([]);
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <form className="api-key-form" aria-label="New API key" onSubmit={(e) => void submit(e)}>
      <label>
        Name
        <input value={name} onChange={(e) => setName(e.target.value)} maxLength={100} required />
      </label>
      <label>
        Expires (optional)
        <input type="date" value={expires} onChange={(e) => setExpires(e.target.value)} />
      </label>
      <button
        type="button"
        className="button-secondary"
        onClick={() => setChosen(PHONE_PRESET.filter((p) => grantable.includes(p)))}
      >
        Phone (Capture app)
      </button>
      <fieldset>
        <legend>Permissions (only those your Role grants)</legend>
        {grantable.map((permission) => (
          <label key={permission}>
            <input type="checkbox" checked={chosen.includes(permission)} onChange={() => toggle(permission)} />
            {permission}
          </label>
        ))}
      </fieldset>
      {error && <p className="error-text" role="alert">{error}</p>}
      <button type="submit" disabled={chosen.length === 0 || !name.trim()}>Create API key</button>
    </form>
  );
}
