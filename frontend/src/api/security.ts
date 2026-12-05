import { getApiBase } from "./baseUrl";
import { ApiHttpError } from "./errors";
import { apiFetch } from "./http";

export const ATTACKERS = [
  { name: "script-kiddie", rate: "100 guesses/s" },
  { name: "identity-thief", rate: "10,000 guesses/s" },
  { name: "crime-ring", rate: "1,000,000 guesses/s" },
  { name: "government", rate: "1,000,000,000 guesses/s" },
] as const;

export type SecuritySettings = {
  password_min_length: number;
  password_history: number;
  password_attacker: string;
  password_crack_time: string;
  session_idle_timeout: string;
  session_max_lifetime: string;
  password_required_log10: number;
};

export type SecuritySettingsUpdate = Partial<Omit<SecuritySettings, "password_required_log10">>;

export type PasswordCheck = {
  acceptable: boolean;
  guesses_log10: number;
  required_log10: number;
  strength: string;
  warning: string;
  suggestions: string[];
};

const JSON_HEADERS = { "Content-Type": "application/json" };

async function detailOf(response: Response): Promise<string> {
  const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
  if (body && typeof body.detail === "string") return body.detail;
  return `Request failed (HTTP ${response.status}).`;
}

async function json<T>(response: Response): Promise<T> {
  if (!response.ok) throw new ApiHttpError(response.status, await detailOf(response));
  return (await response.json()) as T;
}

export async function getSecuritySettings(): Promise<SecuritySettings> {
  return json(await apiFetch(`${getApiBase()}/security-settings`));
}

export async function updateSecuritySettings(changes: SecuritySettingsUpdate): Promise<SecuritySettings> {
  return json(
    await apiFetch(`${getApiBase()}/security-settings`, {
      method: "PATCH",
      headers: JSON_HEADERS,
      body: JSON.stringify(changes),
    }),
  );
}

/** The server's verdict on a candidate password, for live feedback while it is typed. */
/** The policy verdict for the signed-in User, or for ``username`` (judged without their history). */
export async function checkPassword(password: string, username?: string): Promise<PasswordCheck> {
  return json(
    await apiFetch(`${getApiBase()}/auth/password-check`, {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify(username ? { password, username } : { password }),
    }),
  );
}
