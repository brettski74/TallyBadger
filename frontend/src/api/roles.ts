import { getApiBase } from "./baseUrl";
import { ApiHttpError, readApiErrorMessage } from "./errors";
import { apiFetch } from "./http";

export type Permission = { name: string; resource: string; action: string };

export type Role = {
  id: number;
  name: string;
  is_builtin: boolean;
  permissions: string[];
  users: string[];
  created_at: string;
  updated_at: string;
};

/** The built-in Role that only the System user holds. */
export const SYSTEM_ROLE = "System";

const JSON_HEADERS = { "Content-Type": "application/json" };

async function jsonOrThrow<T>(response: Response): Promise<T> {
  if (!response.ok) throw new ApiHttpError(response.status, await readApiErrorMessage(response));
  return (await response.json()) as T;
}

export async function listPermissions(): Promise<Permission[]> {
  return jsonOrThrow(await apiFetch(`${getApiBase()}/permissions`));
}

export async function listRoles(): Promise<Role[]> {
  return jsonOrThrow(await apiFetch(`${getApiBase()}/roles`));
}

export async function createRole(name: string, permissions: string[]): Promise<Role> {
  return jsonOrThrow(
    await apiFetch(`${getApiBase()}/roles`, {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ name, permissions }),
    }),
  );
}

export async function updateRole(id: number, name: string, permissions: string[]): Promise<Role> {
  return jsonOrThrow(
    await apiFetch(`${getApiBase()}/roles/${id}`, {
      method: "PATCH",
      headers: JSON_HEADERS,
      body: JSON.stringify({ name, permissions }),
    }),
  );
}

/** Refused with 409 while any User still has the Role. */
export async function deleteRole(id: number): Promise<void> {
  const response = await apiFetch(`${getApiBase()}/roles/${id}`, { method: "DELETE" });
  if (!response.ok) throw new ApiHttpError(response.status, await readApiErrorMessage(response));
}
