import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Permission, Role } from "../api/roles";
import { RolesSection } from "./RolesSection";

type Reply = { status: number; body?: unknown };

const PERMISSIONS: Permission[] = [
  { name: "accounts:read", resource: "accounts", action: "read" },
  { name: "accounts:create", resource: "accounts", action: "create" },
  { name: "reports:read", resource: "reports", action: "read" },
  { name: "roles:manage", resource: "roles", action: "manage" },
];

function role(id: number, name: string, overrides: Partial<Role> = {}): Role {
  return {
    id, name, is_builtin: false, permissions: [], users: [],
    created_at: "2026-12-01T09:00:00Z", updated_at: "2026-12-01T09:00:00Z",
    ...overrides,
  };
}

const ADMINISTRATOR = role(1, "Administrator", {
  is_builtin: true, permissions: PERMISSIONS.map((p) => p.name), users: ["admin"],
});
const VIEWER = role(3, "Viewer", { is_builtin: true, permissions: ["accounts:read", "reports:read"] });

/** A tiny fake of the /roles and /permissions API holding its own list. */
function serveRoles(initial: Role[], failures: Record<string, Reply> = {}) {
  let roles = [...initial];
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
      if (key === "GET /permissions") return reply({ status: 200, body: PERMISSIONS });
      if (key === "GET /roles") return reply({ status: 200, body: roles });
      if (key === "POST /roles") {
        const created = role(10, body.name, { permissions: body.permissions });
        roles = [...roles, created];
        return reply({ status: 201, body: created });
      }
      const match = path.match(/^\/roles\/(\d+)$/);
      if (match && method === "PATCH") {
        roles = roles.map((r) => (r.id === Number(match[1]) ? { ...r, ...body } : r));
        return reply({ status: 200, body: roles.find((r) => r.id === Number(match[1])) });
      }
      if (match && method === "DELETE") {
        roles = roles.filter((r) => r.id !== Number(match[1]));
        return reply({ status: 204 });
      }
      return reply({ status: 404 });
    }),
  );
  return calls;
}

function row(name: string): HTMLElement {
  return screen.getByRole("row", { name });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("RolesSection", () => {
  it("lists Roles with their Permissions and Users; built-in Roles are view-only", async () => {
    serveRoles([ADMINISTRATOR, VIEWER, role(10, "Accountant", { permissions: ["reports:read"], users: ["bea", "cara"] })]);
    render(<RolesSection />);
    expect(await screen.findByText("Accountant")).toBeInTheDocument();
    expect(within(row("Administrator")).getByText("All")).toBeInTheDocument();
    expect(within(row("Administrator")).getByText("admin")).toBeInTheDocument();
    expect(within(row("Administrator")).getByRole("button", { name: "View Administrator" })).toBeInTheDocument();
    expect(within(row("Administrator")).queryByRole("button", { name: /Edit|Delete/ })).not.toBeInTheDocument();
    expect(within(row("Accountant")).getByText("bea, cara")).toBeInTheDocument();
    expect(within(row("Accountant")).getByRole("button", { name: "Edit Accountant" })).toBeInTheDocument();
  });

  it("shows a built-in Role's Permissions read-only", async () => {
    serveRoles([VIEWER]);
    render(<RolesSection />);
    await screen.findByText("Viewer");
    fireEvent.click(screen.getByRole("button", { name: "View Viewer" }));
    const dialog = screen.getByRole("dialog", { name: "Viewer" });
    expect(within(dialog).getByLabelText("accounts:read")).toBeChecked();
    expect(within(dialog).getByLabelText("accounts:read")).toBeDisabled();
    expect(within(dialog).getByLabelText("accounts:create")).not.toBeChecked();
    expect(within(dialog).queryByRole("button", { name: "Save" })).not.toBeInTheDocument();
  });

  it("creates a Role by ticking Permissions from the full list", async () => {
    const calls = serveRoles([ADMINISTRATOR]);
    render(<RolesSection />);
    await screen.findByText("Administrator");
    await waitFor(() => expect(screen.getByRole("button", { name: "New Role" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "New Role" }));
    const dialog = screen.getByRole("dialog", { name: "New Role" });
    expect(within(dialog).getAllByRole("checkbox")).toHaveLength(PERMISSIONS.length);
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Accountant" } });
    fireEvent.click(within(dialog).getByLabelText("reports:read"));
    fireEvent.click(within(dialog).getByLabelText("accounts:read"));
    fireEvent.click(within(dialog).getByRole("button", { name: "Create" }));
    expect(await screen.findByRole("row", { name: "Accountant" })).toBeInTheDocument();
    expect(calls.find((c) => c.key === "POST /roles")?.body).toEqual({
      name: "Accountant", permissions: ["accounts:read", "reports:read"],
    });
    expect(screen.getByRole("status")).toHaveTextContent("Created Role Accountant.");
  });

  it("edits a custom Role's name and Permissions, saving with Ctrl+S", async () => {
    const calls = serveRoles([role(10, "Accountant", { permissions: ["reports:read"] })]);
    render(<RolesSection />);
    await screen.findByText("Accountant");
    fireEvent.click(screen.getByRole("button", { name: "Edit Accountant" }));
    const dialog = screen.getByRole("dialog", { name: "Edit Role Accountant" });
    expect(within(dialog).getByLabelText("reports:read")).toBeChecked();
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Auditor" } });
    fireEvent.click(within(dialog).getByLabelText("reports:read"));
    fireEvent.click(within(dialog).getByLabelText("accounts:read"));
    fireEvent.keyDown(within(dialog).getByLabelText("Name"), { key: "s", ctrlKey: true });
    expect(await screen.findByRole("row", { name: "Auditor" })).toBeInTheDocument();
    expect(calls.find((c) => c.key === "PATCH /roles/10")?.body).toEqual({
      name: "Auditor", permissions: ["accounts:read"],
    });
  });

  it("deletes an unassigned custom Role", async () => {
    serveRoles([role(10, "Temp")]);
    render(<RolesSection />);
    await screen.findByText("Temp");
    fireEvent.click(screen.getByRole("button", { name: "Delete Temp" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Deleted Role Temp.");
    expect(screen.queryByRole("row", { name: "Temp" })).not.toBeInTheDocument();
  });

  it("shows the server's message when deleting an assigned Role is refused", async () => {
    serveRoles([role(10, "Accountant", { users: ["bea"] })], {
      "DELETE /roles/10": { status: 409, body: { detail: "Role Accountant is still assigned to Users bea." } },
    });
    render(<RolesSection />);
    await screen.findByText("Accountant");
    fireEvent.click(screen.getByRole("button", { name: "Delete Accountant" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Role Accountant is still assigned to Users bea.");
    expect(row("Accountant")).toBeInTheDocument();
  });

  it("shows the server's 403 message, naming the missing Permission", async () => {
    serveRoles([], { "GET /roles": { status: 403, body: { detail: "Missing permission roles:manage." } } });
    render(<RolesSection />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Missing permission roles:manage.");
  });

  it("keeps the dialog open with the server's message when saving fails", async () => {
    serveRoles([ADMINISTRATOR], {
      "POST /roles": { status: 409, body: { detail: "Role 'Administrator' already exists." } },
    });
    render(<RolesSection />);
    await screen.findByText("Administrator");
    await waitFor(() => expect(screen.getByRole("button", { name: "New Role" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "New Role" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Administrator" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Role 'Administrator' already exists.");
    expect(screen.getByRole("dialog", { name: "New Role" })).toBeInTheDocument();
  });
});
