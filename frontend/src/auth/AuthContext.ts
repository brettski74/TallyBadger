import { createContext, useContext } from "react";

import type { Identity } from "../api/auth";

export type AuthContextValue = {
  user: Identity;
  onSignedOut: () => void;
  onPasswordChanged: (user: Identity) => void;
};

export const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue | null {
  return useContext(AuthContext);
}
