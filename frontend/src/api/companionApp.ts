import { getApiBase } from "./baseUrl";
import { ApiHttpError, readApiErrorMessage } from "./errors";
import { apiFetch } from "./http";

export type CompanionAppVersion = { version_name: string; version_code: number };

/** Where the phone downloads the Companion app from (public; the Instance serves its own release's APK). */
export function companionAppApkUrl(): string {
  return `${getApiBase() || window.location.origin}/companion-app/apk`;
}

/** The Companion app version this Instance bundles, or null when it bundles none (run from source). */
export async function getCompanionAppVersion(): Promise<CompanionAppVersion | null> {
  const response = await apiFetch(`${getApiBase()}/companion-app/version`);
  if (response.status === 404) return null;
  if (!response.ok) throw new ApiHttpError(response.status, await readApiErrorMessage(response));
  return (await response.json()) as CompanionAppVersion;
}
