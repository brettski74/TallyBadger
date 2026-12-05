import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Role } from "../api/roles";
import type { User } from "../api/users";
import { AuthContext } from "../auth/AuthContext";
import { UsersSection } from "./UsersSection";

type Reply = { status: number; body?: unknown };

function user(username: string, overrides: Partial<User> = {}): User {
  return {
    username,
    is_system: username === "system",
    is_active: true,
    must_change_password: false,
    password_changed_at: null,
    created_at: "2026-12-01T09:00:00Z",
    updated_at: "2026-12-01T09:00:00Z",
    role_id: username === "system" ? 4 : 1,
    role: username === "system" ? "System" : "Administrator",
    ...overrides,
  };
}

function role(id: number, name: string): Role {
  return {
    id, name, is_builtin: true, permissions: [], users: [],
    created_at: "2026-12-01T09:00:00Z", updated_at: "2026-12-01T09:00:00Z",
  };
}

const ROLES = [role(1, "Administrator"), role(2, "Bookkeeper"), role(3, "Viewer"), role(4, "System")];

/** A tiny fake of the /users API holding its own list. */
function serveUsers(initial: User[], failures: Record<string, Reply> = {}) {
  let users = [...initial];
  const calls: { key: string; body?: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = new URL(String(input), "http://localhost").pathname;
      const key = `${method} ${path}`;
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ key, body });
      const reply = (r: Reply) =>
        new Response(r.body === undefined ? null : JSON.stringify(r.body), { status: r.status });
      if (failures[key]) return reply(failures[key]);
      if (key === "GET /users") return reply({ status: 200, body: users });
      if (key === "GET /roles") return reply({ status: 200, body: ROLES });
      if (key === "POST /users") {
        const assigned = ROLES.find((r) => r.id === body.role_id)!;
        const created = user(body.username, { must_change_password: true, role_id: assigned.id, role: assigned.name });
        users = [...users, created];
        return reply({ status: 201, body: { ...created, temporary_password: "Gen3ratedTemp0rary" } });
      }
      const match = path.match(/^\/users\/([^/]+)(\/password)?$/);
      if (match) {
        users = users.map((u) =>
          u.username !== match[1]
            ? u
            : match[2]
              ? { ...u, must_change_password: true }
              : body.role_id !== undefined
                ? { ...u, role_id: body.role_id, role: ROLES.find((r) => r.id === body.role_id)!.name }
                : { ...u, is_active: body.is_active },
        );
        const updated = users.find((u) => u.username === match[1]);
        return reply({ status: 200, body: match[2] ? { ...updated, temporary_password: "Re5etTemp0rary" } : updated });
      }
      return reply({ status: 404 });
    }),
  );
  return calls;
}

function row(username: string): HTMLElement {
  return screen.getByRole("row", { name: new RegExp(`^${username}\\b`) });
}

function disclosure(): HTMLElement {
  return screen.getByRole("status", { name: "Temporary password" });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("UsersSection", () => {
  it("lists Users with their status and shows the System user read-only", async () => {
    serveUsers([
      user("system"),
      user("admin"),
      user("bea", { must_change_password: true }),
      user("carl", { is_active: false }),
    ]);
    render(<UsersSection />);
    expect(await screen.findByText("admin")).toBeInTheDocument();
    expect(within(row("system")).getByText("System user (read-only)")).toBeInTheDocument();
    expect(within(row("system")).queryAllByRole("button")).toHaveLength(0);
    expect(within(row("admin")).getByText("Active")).toBeInTheDocument();
    expect(within(row("bea")).getByText("Must change password")).toBeInTheDocument();
    expect(within(row("carl")).getByText("Disabled")).toBeInTheDocument();
  });

  it("creates a User with a generated temporary password, shown once", async () => {
    const calls = serveUsers([user("system"), user("admin")]);
    render(<UsersSection />);
    await screen.findByText("admin");
    fireEvent.click(screen.getByRole("button", { name: /^New User/ }));
    const dialog = screen.getByRole("dialog", { name: "New User" });
    expect(within(dialog).queryByLabelText(/password/i)).not.toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText("Username"), { target: { value: "bea" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create" }));
    expect(await screen.findByRole("row", { name: "bea Must change password" })).toBeInTheDocument();
    expect(calls.find((c) => c.key === "POST /users")?.body).toEqual({ username: "bea", role_id: 3 });
    expect(calls.some((c) => c.key === "POST /auth/password-check")).toBe(false);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(disclosure()).toHaveTextContent("Give bea this temporary password.");
    expect(within(disclosure()).getByText("Gen3ratedTemp0rary")).toBeInTheDocument();
    fireEvent.click(within(disclosure()).getByRole("button", { name: "Done" }));
    expect(screen.queryByText("Gen3ratedTemp0rary")).not.toBeInTheDocument();
  });

  it("copies the temporary password", async () => {
    const writeText = vi.fn(async () => {});
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    serveUsers([user("system"), user("admin")]);
    render(<UsersSection />);
    await screen.findByText("admin");
    fireEvent.click(screen.getByRole("button", { name: /^New User/ }));
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "bea" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    fireEvent.click(within(await screen.findByRole("status", { name: "Temporary password" }))
      .getByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledWith("Gen3ratedTemp0rary");
  });

  it("creates a User with the Role chosen in the dialog, never offering System", async () => {
    const calls = serveUsers([user("system"), user("admin")]);
    render(<UsersSection />);
    await screen.findByText("admin");
    fireEvent.click(screen.getByRole("button", { name: /^New User/ }));
    const dialog = screen.getByRole("dialog", { name: "New User" });
    const roleSelect = within(dialog).getByLabelText("Role");
    expect(within(roleSelect).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Administrator", "Bookkeeper", "Viewer",
    ]);
    expect(roleSelect).toHaveDisplayValue("Viewer");
    fireEvent.change(roleSelect, { target: { value: "2" } });
    fireEvent.change(within(dialog).getByLabelText("Username"), { target: { value: "bea" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create" }));
    expect(await within(await screen.findByRole("row", { name: /^bea\b/ })).findByLabelText("Role for bea"))
      .toHaveDisplayValue("Bookkeeper");
    expect(calls.find((c) => c.key === "POST /users")?.body).toMatchObject({ role_id: 2 });
  });

  it("changes a User's Role, which signs them out", async () => {
    const calls = serveUsers([user("system"), user("bea", { role_id: 3, role: "Viewer" })]);
    render(<UsersSection />);
    await screen.findByText("bea");
    expect(within(row("system")).getByText("System")).toBeInTheDocument();
    expect(within(row("system")).queryByRole("combobox")).not.toBeInTheDocument();
    const select = within(row("bea")).getByLabelText("Role for bea");
    await waitFor(() => expect(select).toHaveDisplayValue("Viewer"));
    fireEvent.change(select, { target: { value: "2" } });
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Changed bea's Role to Bookkeeper and signed them out.",
    );
    expect(select).toHaveDisplayValue("Bookkeeper");
    expect(calls.find((c) => c.key === "PATCH /users/bea")?.body).toEqual({ role_id: 2 });
  });

  it("shows the server's 403 message when a Role change is not allowed", async () => {
    serveUsers([user("system"), user("bea", { role_id: 3, role: "Viewer" })], {
      "PATCH /users/bea": { status: 403, body: { detail: "Missing permission users:manage." } },
    });
    render(<UsersSection />);
    await screen.findByText("bea");
    const select = within(row("bea")).getByLabelText("Role for bea");
    await waitFor(() => expect(select).toHaveDisplayValue("Viewer"));
    fireEvent.change(select, { target: { value: "1" } });
    expect(await screen.findByRole("alert")).toHaveTextContent("Missing permission users:manage.");
    expect(select).toHaveDisplayValue("Viewer");
  });

  it("opens New User with Ctrl+Shift+N", async () => {
    serveUsers([user("system")]);
    render(<UsersSection />);
    await screen.findByText("system");
    fireEvent.keyDown(document, { key: "N", ctrlKey: true, shiftKey: true });
    expect(screen.getByRole("dialog", { name: "New User" })).toBeInTheDocument();
  });

  it("shows the server's message when creation is refused", async () => {
    serveUsers([user("system"), user("admin")], {
      "POST /users": { status: 409, body: { detail: "User 'admin' already exists." } },
    });
    render(<UsersSection />);
    await screen.findByText("admin");
    fireEvent.click(screen.getByRole("button", { name: /^New User/ }));
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "admin" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("User 'admin' already exists.");
    expect(screen.getByRole("dialog", { name: "New User" })).toBeInTheDocument();
  });

  it("disables and re-enables a User", async () => {
    const calls = serveUsers([user("system"), user("bea")]);
    render(<UsersSection />);
    await screen.findByText("bea");
    fireEvent.click(within(row("bea")).getByRole("button", { name: "Disable bea" }));
    expect(await within(row("bea")).findByText("Disabled")).toBeInTheDocument();
    expect(calls.find((c) => c.key === "PATCH /users/bea")?.body).toEqual({ is_active: false });
    fireEvent.click(within(row("bea")).getByRole("button", { name: "Enable bea" }));
    expect(await within(row("bea")).findByText("Active")).toBeInTheDocument();
  });

  it("does not offer to disable the signed-in User", async () => {
    serveUsers([user("system"), user("admin"), user("bea")]);
    const identity = { username: "admin", role: null, permissions: [], must_change_password: false };
    render(
      <AuthContext.Provider value={{ user: identity, onSignedOut: () => {}, onPasswordChanged: () => {} }}>
        <UsersSection />
      </AuthContext.Provider>,
    );
    await screen.findByText("bea");
    expect(within(row("admin")).getByRole("button", { name: "Disable admin" })).toBeDisabled();
    expect(within(row("bea")).getByRole("button", { name: "Disable bea" })).toBeEnabled();
  });

  it("resets a User's password to a generated temporary one, shown once", async () => {
    const calls = serveUsers([user("system"), user("bea")]);
    render(<UsersSection />);
    await screen.findByText("bea");
    fireEvent.click(within(row("bea")).getByRole("button", { name: "Reset password for bea" }));
    const dialog = screen.getByRole("dialog", { name: "Reset password for bea" });
    expect(within(dialog).queryByLabelText(/password/i)).not.toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Reset password" }));
    expect(await within(row("bea")).findByText("Must change password")).toBeInTheDocument();
    expect(calls.find((c) => c.key === "POST /users/bea/password")?.body).toBeUndefined();
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(within(disclosure()).getByText("Re5etTemp0rary")).toBeInTheDocument();
  });

  it("shows a list error above the table", async () => {
    serveUsers([], { "GET /users": { status: 500, body: { detail: "Database unavailable." } } });
    render(<UsersSection />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Database unavailable.");
  });
});
