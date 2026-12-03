import { apiFetch } from "./http";
import { getApiBase } from "./baseUrl";
import { readApiErrorMessage } from "./errors";

export interface InstanceIdentity {
  release: string;
  instance_name: string;
  instance_kind: "prod" | "uat";
}

export async function getInstanceIdentity(): Promise<InstanceIdentity> {
  const response = await apiFetch(`${getApiBase()}/health`);
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  const identity = (await response.json()) as Partial<InstanceIdentity> | null;
  if (
    typeof identity?.release !== "string" ||
    typeof identity.instance_name !== "string" ||
    (identity.instance_kind !== "prod" && identity.instance_kind !== "uat")
  ) {
    throw new Error("Invalid instance identity");
  }
  return { release: identity.release, instance_name: identity.instance_name, instance_kind: identity.instance_kind };
}
