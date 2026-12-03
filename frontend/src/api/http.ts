type Listener = () => void;

const unauthorizedListeners = new Set<Listener>();

/** Called whenever an API call answers 401 (no live Session); the sign-in gate listens. */
export function onUnauthorized(listener: Listener): () => void {
  unauthorizedListeners.add(listener);
  return () => {
    unauthorizedListeners.delete(listener);
  };
}

/** `fetch` for API calls: a 401 sends the person to sign in. */
export async function apiFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const response = await fetch(input, init);
  if (response.status === 401) {
    unauthorizedListeners.forEach((listener) => listener());
  }
  return response;
}
