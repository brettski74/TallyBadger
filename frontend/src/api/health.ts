import { getApiBase } from "./baseUrl";
import { readApiErrorMessage } from "./errors";

export interface InstanceIdentity {
  release: string;
  instance_name: string;
  instance_kind: "prod" | "uat";
}

export async function getInstanceIdentity(): Promise<InstanceIdentity> {
  const response = await fetch(`${getApiBase()}/health`);
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return (await response.json()) as InstanceIdentity;
}
