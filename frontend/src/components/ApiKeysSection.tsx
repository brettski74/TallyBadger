import { useAuth } from "../auth/AuthContext";
import { ApiKeysPanel } from "./ApiKeysPanel";

/** Configuration → API keys: every User's keys, for administrators (users:manage) to review and revoke. */
export function ApiKeysSection() {
  const auth = useAuth();
  const permissions = auth?.user.permissions ?? [];
  if (!permissions.includes("users:manage")) return null;
  return (
    <section className="card journal-card-wide api-keys-section">
      <h2>API keys</h2>
      <p className="muted">
        Keys act for their User with the key's permissions that the User's Role still grants. The System key is
        managed with <code>tbad rotate-service-key</code> and can't be revoked here.
      </p>
      <ApiKeysPanel all />
    </section>
  );
}

/** My API keys (from the user menu): the signed-in User's own keys, with a form for a new one. */
export function MyApiKeysSection() {
  const auth = useAuth();
  const permissions = auth?.user.permissions ?? [];
  if (!permissions.includes("api-keys:create")) return null;
  return (
    <section className="card journal-card-wide api-keys-section">
      <h2>My API keys</h2>
      <p className="muted">
        A key lets a program act as you. It carries only the permissions you choose, and only while your Role still
        grants them.
      </p>
      <ApiKeysPanel grantable={permissions} />
    </section>
  );
}
