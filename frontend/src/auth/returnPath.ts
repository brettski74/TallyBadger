const LOGIN_PREFIX = "#login";

/** The in-app location to come back to after signing in (the hash without `#`). */
export function currentReturnPath(): string {
  const hash = window.location.hash;
  if (hash.startsWith(LOGIN_PREFIX)) {
    return new URLSearchParams(hash.slice(hash.indexOf("?") + 1)).get("return") ?? "";
  }
  return hash.replace(/^#/, "");
}

export function goToLogin(): void {
  const returnTo = currentReturnPath();
  const target = returnTo ? `${LOGIN_PREFIX}?return=${encodeURIComponent(returnTo)}` : LOGIN_PREFIX;
  window.history.replaceState(null, "", target);
}

export function returnFromLogin(): void {
  const returnTo = currentReturnPath();
  window.history.replaceState(null, "", returnTo ? `#${returnTo}` : window.location.pathname);
}
