import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ApiKey } from "../api/apiKeys";
import type { Identity } from "../api/auth";
import { AuthContext } from "../auth/AuthContext";
import { UserMenu } from "../auth/UserMenu";
import { ApiKeysSection } from "./ApiKeysSection";

const SECRET = "tb_0123456789abcdef_" + "A".repeat(43);

function apiKey(id: number, name: string, overrides: Partial<ApiKey> = {}): ApiKey {
  return {
    id, name, username: "alice", permissions: ["accounts:read"], is_system: false,
    created_at: "2026-12-01T09:00:00Z", last_used_at: null, expires_at: null, revoked_at: null,
    ...overrides,
  };
}

/** A tiny fake of the /api-keys API holding its own list. */
function serveKeys(initial: ApiKey[]) {
  let keys = [...initial];
  const calls: { key: string; body?: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const url = new URL(String(input), "http://localhost");
      const key = `${method} ${url.pathname}${url.search}`;
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ key, body });
      const reply = (status: number, value?: unknown) =>
        new Response(value === undefined ? null : JSON.stringify(value), { status });
      if (method === "GET") return reply(200, keys);
      if (key === "POST /api-keys") {
        const created = apiKey(99, body.name, { permissions: body.permissions, expires_at: body.expires_at });
        keys = [created, ...keys];
        return reply(201, { ...created, secret: SECRET });
      }
      const match = url.pathname.match(/^\/api-keys\/(\d+)$/);
      if (method === "DELETE" && match) {
        keys = keys.map((k) => (k.id === Number(match[1]) ? { ...k, revoked_at: "2026-12-02T10:00:00Z" } : k));
        return reply(204);
      }
      return reply(404, { detail: "Not found" });
    }),
  );
  return calls;
}

function renderAs(ui: React.ReactNode, permissions: string[]) {
  const user: Identity = { username: "alice", must_change_password: false, permissions } as Identity;
  return render(
    <AuthContext.Provider value={{ user, onSignedOut: () => {}, onPasswordChanged: () => {} }}>{ui}</AuthContext.Provider>,
  );
}

function openMyKeys() {
  fireEvent.click(screen.getByRole("button", { name: "alice" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "My API keys" }));
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("My API keys", () => {
  it("is only in the user menu with api-keys:create", () => {
    serveKeys([]);
    renderAs(<UserMenu />, ["accounts:read"]);
    fireEvent.click(screen.getByRole("button", { name: "alice" }));
    expect(screen.queryByRole("menuitem", { name: "My API keys" })).toBeNull();
  });

  it("offers only the Role's permissions and shows the secret once", async () => {
    const calls = serveKeys([]);
    renderAs(<UserMenu />, ["accounts:read", "api-keys:create", "journal-entries:create"]);
    openMyKeys();
    const form = await screen.findByRole("form", { name: "New API key" });
    const offered = within(form).getAllByRole("checkbox").map((box) => box.parentElement?.textContent);
    expect(offered).toEqual(["accounts:read", "api-keys:create", "journal-entries:create"]);

    fireEvent.change(within(form).getByLabelText("Name"), { target: { value: "phone" } });
    fireEvent.click(within(form).getByLabelText("journal-entries:create"));
    fireEvent.click(within(form).getByRole("button", { name: "Create API key" }));

    const shown = await screen.findByRole("status", { name: "New API key secret" });
    expect(shown.textContent).toContain(SECRET);
    expect(calls.find((c) => c.key === "POST /api-keys")?.body).toEqual({
      name: "phone", permissions: ["journal-entries:create"], expires_at: null,
    });
    expect(await screen.findByRole("cell", { name: "phone" })).toBeTruthy();

    fireEvent.click(within(shown).getByRole("button", { name: "Done" }));
    expect(screen.queryByText(SECRET)).toBeNull();
    expect(screen.getByRole("form", { name: "New API key" })).toBeTruthy();
  });

  it("lists your keys and revokes one", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const calls = serveKeys([apiKey(1, "phone", { last_used_at: "2026-12-02T08:00:00Z" })]);
    renderAs(<UserMenu />, ["accounts:read", "api-keys:create"]);
    openMyKeys();
    fireEvent.click(await screen.findByRole("button", { name: "Revoke phone" }));
    await waitFor(() => expect(screen.getByText(/^Revoked /)).toBeTruthy());
    expect(calls.map((c) => c.key)).toContain("DELETE /api-keys/1");
    expect(calls[0].key).toBe("GET /api-keys");
    expect(screen.queryByRole("button", { name: "Revoke phone" })).toBeNull();
  });
});

describe("Configuration → API keys", () => {
  it("shows every User's keys with users:manage alone", async () => {
    const calls = serveKeys([apiKey(2, "script", { username: "bea" })]);
    renderAs(<ApiKeysSection />, ["users:manage"]);
    expect(await screen.findByRole("button", { name: "Revoke script" })).toBeTruthy();
    expect(calls[0].key).toBe("GET /api-keys?all=true");
  });

  it("is hidden without users:manage", () => {
    serveKeys([]);
    const { container } = renderAs(<ApiKeysSection />, ["api-keys:create"]);
    expect(container.textContent).toBe("");
  });

  it("shows every User's keys, revokes another User's, and leaves the System key read-only", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const calls = serveKeys([
      apiKey(1, "System API key", { username: "system", is_system: true, permissions: ["backup:export"] }),
      apiKey(2, "script", { username: "bea" }),
    ]);
    renderAs(<ApiKeysSection />, ["api-keys:create", "users:manage"]);
    const systemRow = (await screen.findByRole("cell", { name: "System API key" })).closest("tr")!;
    expect(within(systemRow).getByText("System key (read-only)")).toBeTruthy();
    expect(within(systemRow).queryByRole("button")).toBeNull();
    expect(screen.queryByRole("form", { name: "New API key" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Revoke script" }));
    await waitFor(() => expect(calls.map((c) => c.key)).toContain("DELETE /api-keys/2"));
    expect(calls[0].key).toBe("GET /api-keys?all=true");
  });
});
