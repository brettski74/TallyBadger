import { useAuth } from "../auth/AuthContext";
import { ApiKeysPanel } from "./ApiKeysPanel";

/** Configuration → API keys: every User's keys, for administrators (users:manage) to review and revoke. */
export function ApiKeysSection() {
  const auth = useAuth();
  const permissions = auth?.user.permissions ?? [];
  if (!permissions.includes("users:manage") || !permissions.includes("api-keys:create")) return null;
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
