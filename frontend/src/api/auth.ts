import { getApiBase } from "./baseUrl";
import { ApiHttpError } from "./errors";
import { apiFetch } from "./http";

export type Identity = {
  username: string;
  role: string | null;
  permissions: string[];
  must_change_password: boolean;
};

export type SessionState = { kind: "signedIn"; user: Identity } | { kind: "signedOut"; usersExist: boolean };

async function detailOf(response: Response): Promise<string> {
  try {
    const body: unknown = await response.json();
    if (typeof body === "object" && body !== null && typeof (body as { detail?: unknown }).detail === "string") {
      return (body as { detail: string }).detail;
    }
  } catch {
    // fall through
  }
  return `Request failed (HTTP ${response.status}).`;
}

const JSON_HEADERS = { "Content-Type": "application/json" };

export async function getSession(): Promise<SessionState> {
  const response = await fetch(`${getApiBase()}/auth/me`);
  if (response.status === 401) {
    const body = (await response.json().catch(() => ({}))) as { users_exist?: boolean };
    return { kind: "signedOut", usersExist: body.users_exist !== false };
  }
  if (!response.ok) throw new ApiHttpError(response.status, await detailOf(response));
  return { kind: "signedIn", user: (await response.json()) as Identity };
}

export async function signIn(username: string, password: string): Promise<Identity> {
  const response = await fetch(`${getApiBase()}/auth/login`, {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ username, password }),
  });
  if (!response.ok) throw new ApiHttpError(response.status, await detailOf(response));
  return (await response.json()) as Identity;
}

export async function signOut(): Promise<void> {
  const response = await apiFetch(`${getApiBase()}/auth/logout`, { method: "POST" });
  if (!response.ok && response.status !== 401) {
    throw new ApiHttpError(response.status, await detailOf(response));
  }
}

export async function changePassword(currentPassword: string, newPassword: string): Promise<Identity> {
  const response = await apiFetch(`${getApiBase()}/auth/password`, {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
  });
  if (!response.ok) throw new ApiHttpError(response.status, await detailOf(response));
  return (await response.json()) as Identity;
}
