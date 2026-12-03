import { useCallback } from "react";

import { useAuth } from "./AuthContext";

/** True when the signed-in User holds every one of `permissions`. */
export type Can = (...permissions: string[]) => boolean;

/**
 * Checks the signed-in User's Permissions (from `/auth/me`) to decide which tabs and controls to show.
 * Outside the sign-in gate (a component rendered on its own) everything shows; the server still refuses.
 */
export function useCan(): Can {
  const auth = useAuth();
  const granted = auth?.user.permissions;
  return useCallback(
    (...permissions: string[]) => granted == null || permissions.every((p) => granted.includes(p)),
    [granted],
  );
}
