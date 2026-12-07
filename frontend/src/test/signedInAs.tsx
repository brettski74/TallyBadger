import type { ReactElement } from "react";
import { render } from "@testing-library/react";

import { AuthContext } from "../auth/AuthContext";

/** The catalogue from spec #322, resource by resource. */
const CATALOGUE: Record<string, string[]> = {
  accounts: ["read", "create", "update"],
  parties: ["read", "create", "update"],
  "journal-entries": ["read", "create", "update", "delete"],
  attachments: ["read", "create", "delete"],
  "accrual-plans": ["read", "create", "update", "delete"],
  obligations: ["read", "update"],
  settlements: ["create"],
  cheques: ["read", "create", "update"],
  imports: ["execute"],
  "import-batches": ["read", "delete"],
  "import-templates": ["read", "create", "update", "delete"],
  "cel-rule-sets": ["read", "create", "update", "delete"],
  "filter-presets": ["read", "create", "update", "delete"],
  "ledger-settings": ["read", "update"],
  reports: ["read"],
  scanner: ["use"],
  captures: ["create", "read", "review"],
  loans: ["read", "manage"],
  backup: ["export", "import"],
  users: ["manage"],
  roles: ["manage"],
  "api-keys": ["create"],
  "security-settings": ["read", "update"],
};

export const ADMINISTRATOR = Object.entries(CATALOGUE).flatMap(([r, actions]) => actions.map((a) => `${r}:${a}`));
export const BOOKKEEPER = ADMINISTRATOR.filter(
  (p) => !["users:manage", "roles:manage", "security-settings:update", "backup:import"].includes(p),
);
export const VIEWER = ADMINISTRATOR.filter((p) => p.endsWith(":read"));

/** Renders `ui` for a signed-in User holding exactly `permissions`. */
export function renderSignedInAs(permissions: string[], ui: ReactElement) {
  return render(
    <AuthContext.Provider
      value={{
        user: { username: "pat", role: "Test", permissions, must_change_password: false },
        onSignedOut: () => {},
        onPasswordChanged: () => {},
      }}
    >
      {ui}
    </AuthContext.Provider>,
  );
}
