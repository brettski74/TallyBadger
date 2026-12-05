import { getApiBase } from "./baseUrl";
import { ApiHttpError, readApiErrorMessage } from "./errors";
import { apiFetch } from "./http";

export type CaptureAppVersion = { version_name: string; version_code: number };

/** Where the phone downloads the Capture app from (public; the Instance serves its own release's APK). */
export function captureAppApkUrl(): string {
  return `${getApiBase() || window.location.origin}/capture-app/apk`;
}

/** The Capture app version this Instance bundles, or null when it bundles none (run from source). */
export async function getCaptureAppVersion(): Promise<CaptureAppVersion | null> {
  const response = await apiFetch(`${getApiBase()}/capture-app/version`);
  if (response.status === 404) return null;
  if (!response.ok) throw new ApiHttpError(response.status, await readApiErrorMessage(response));
  return (await response.json()) as CaptureAppVersion;
}
