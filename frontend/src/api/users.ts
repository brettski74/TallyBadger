import { getApiBase } from "./baseUrl";
import { ApiHttpError, readApiErrorMessage } from "./errors";
import { apiFetch } from "./http";

export type User = {
  username: string;
  is_system: boolean;
  is_active: boolean;
  must_change_password: boolean;
  password_changed_at: string | null;
  created_at: string;
  updated_at: string;
  role_id: number;
  role: string;
};

const JSON_HEADERS = { "Content-Type": "application/json" };

async function userOrThrow(response: Response): Promise<User> {
  if (!response.ok) throw new ApiHttpError(response.status, await readApiErrorMessage(response));
  return (await response.json()) as User;
}

export async function listUsers(): Promise<User[]> {
  const response = await apiFetch(`${getApiBase()}/users`);
  if (!response.ok) throw new ApiHttpError(response.status, await readApiErrorMessage(response));
  return (await response.json()) as User[];
}

/** Create a User with a Role, who must choose their own password at first sign-in. */
export async function createUser(username: string, temporaryPassword: string, roleId: number): Promise<User> {
  return userOrThrow(
    await apiFetch(`${getApiBase()}/users`, {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ username, password: temporaryPassword, role_id: roleId }),
    }),
  );
}

/** A Role change ends the User's Sessions. */
export async function setUserRole(username: string, roleId: number): Promise<User> {
  return userOrThrow(
    await apiFetch(`${getApiBase()}/users/${encodeURIComponent(username)}`, {
      method: "PATCH",
      headers: JSON_HEADERS,
      body: JSON.stringify({ role_id: roleId }),
    }),
  );
}

/** Disabling ends the User's Sessions and stops them signing in. */
export async function setUserActive(username: string, isActive: boolean): Promise<User> {
  return userOrThrow(
    await apiFetch(`${getApiBase()}/users/${encodeURIComponent(username)}`, {
      method: "PATCH",
      headers: JSON_HEADERS,
      body: JSON.stringify({ is_active: isActive }),
    }),
  );
}

/** Set a new temporary password; ends the User's Sessions. */
export async function resetUserPassword(username: string, temporaryPassword: string): Promise<User> {
  return userOrThrow(
    await apiFetch(`${getApiBase()}/users/${encodeURIComponent(username)}/password`, {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ password: temporaryPassword }),
    }),
  );
}
