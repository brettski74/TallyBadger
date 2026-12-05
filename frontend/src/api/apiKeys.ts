import { getApiBase } from "./baseUrl";
import { ApiHttpError, readApiErrorMessage } from "./errors";
import { apiFetch } from "./http";

export type ApiKey = {
  id: number;
  name: string;
  username: string;
  permissions: string[];
  is_system: boolean;
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
};

/** A just-created key: the only time the server returns its secret. */
export type CreatedApiKey = ApiKey & {
  secret: string;
  /** Lowercase hex SHA-256 of the certificate the Instance serves; null when it serves none (proxy, dev). */
  certificate_sha256: string | null;
};

/** What a phone needs and no more: upload Captures and read the pickers' Accounts and Parties. */
export const PHONE_PRESET = ["captures:create", "accounts:read", "parties:read"];

async function jsonOrThrow<T>(response: Response): Promise<T> {
  if (!response.ok) throw new ApiHttpError(response.status, await readApiErrorMessage(response));
  return (await response.json()) as T;
}

/** Your own keys, or everyone's with ``all`` (needs users:manage). */
export async function listApiKeys(all = false): Promise<ApiKey[]> {
  return jsonOrThrow(await apiFetch(`${getApiBase()}/api-keys${all ? "?all=true" : ""}`));
}

export async function createApiKey(
  name: string,
  permissions: string[],
  expiresAt: string | null,
): Promise<CreatedApiKey> {
  return jsonOrThrow(
    await apiFetch(`${getApiBase()}/api-keys`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, permissions, expires_at: expiresAt }),
    }),
  );
}

export async function revokeApiKey(id: number): Promise<void> {
  const response = await apiFetch(`${getApiBase()}/api-keys/${id}`, { method: "DELETE" });
  if (!response.ok) throw new ApiHttpError(response.status, await readApiErrorMessage(response));
}
