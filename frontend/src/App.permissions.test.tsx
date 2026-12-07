import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import App from "./App";
import { ADMINISTRATOR, BOOKKEEPER, VIEWER, renderSignedInAs } from "./test/signedInAs";

const ALL_TABS = [
  "Accounts", "Journal entries", "Captures", "Cheques", "Parties", "Accrual plans", "Loans",
  "Configuration", "Settlements", "Import rules", "CSV import", "Reports",
];

beforeEach(() => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    if (input.toString().endsWith("/health")) {
      return Response.json({ release: "dev", instance_name: "Test", instance_kind: "prod" });
    }
    if (new URL(input.toString(), "http://test").pathname.endsWith("/cheques")) {
      return Response.json({ cheques: [] });
    }
    if (input.toString().endsWith("/security-settings")) {
      return Response.json({
        password_min_length: 12, password_history: 3, password_attacker: "identity-thief",
        password_crack_time: "3y", session_idle_timeout: "8h", session_max_lifetime: "7d",
        password_required_log10: 11.976,
      });
    }
    return Response.json([]);
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

async function tabNames(): Promise<string[]> {
  const nav = await screen.findByRole("navigation", { name: "Main" });
  return within(nav).getAllByRole("button").map((b) => b.textContent ?? "");
}

describe("Permission-aware tabs", () => {
  it("an Administrator sees every tab", async () => {
    renderSignedInAs(ADMINISTRATOR, <App />);
    expect(await tabNames()).toEqual(ALL_TABS);
  });

  it("a Bookkeeper sees every tab", async () => {
    renderSignedInAs(BOOKKEEPER, <App />);
    expect(await tabNames()).toEqual(ALL_TABS);
  });

  it("a Viewer sees every tab they can read, but not Settlements, which only creates", async () => {
    renderSignedInAs(VIEWER, <App />);
    expect(await tabNames()).toEqual(ALL_TABS.filter((t) => t !== "Settlements"));
  });

  it("shows a tab only with its resource's read", async () => {
    renderSignedInAs(["reports:read", "cheques:read"], <App />);
    expect(await tabNames()).toEqual(["Cheques", "Reports"]);
  });

  it("shows the Captures tab with its pending badge only with captures:read", async () => {
    vi.mocked(fetch).mockImplementation(async (input) => {
      const url = new URL(input.toString(), "http://test");
      if (url.pathname.endsWith("/captures")) return Response.json({ captures: [], pending_count: 3 });
      return Response.json([]);
    });
    renderSignedInAs(["captures:read"], <App />);
    const tab = await screen.findByRole("button", { name: /Captures/ });
    expect(await within(tab).findByText("3")).toBeInTheDocument();
  });

  it("shows the Loans tab with a badge counting Loans with unacknowledged warnings", async () => {
    vi.mocked(fetch).mockImplementation(async (input) => {
      const url = new URL(input.toString(), "http://test");
      if (url.pathname.endsWith("/loans")) return Response.json({ loans: [], loans_with_warnings: 2 });
      return Response.json([]);
    });
    renderSignedInAs(["loans:read"], <App />);
    const tab = await screen.findByRole("button", { name: /Loans/ });
    expect(await within(tab).findByLabelText("2 Loans with warnings")).toHaveTextContent("2");
  });

  it("shows no Loans badge when no Loan has unacknowledged warnings", async () => {
    vi.mocked(fetch).mockImplementation(async (input) => {
      const url = new URL(input.toString(), "http://test");
      if (url.pathname.endsWith("/loans")) return Response.json({ loans: [], loans_with_warnings: 0 });
      return Response.json([]);
    });
    renderSignedInAs(["loans:read"], <App />);
    await waitFor(() =>
      expect(vi.mocked(fetch).mock.calls.some(([input]) => input.toString().endsWith("/loans"))).toBe(true),
    );
    const tab = await screen.findByRole("button", { name: /Loans/ });
    expect(within(tab).queryByLabelText(/Loans with warnings/)).not.toBeInTheDocument();
  });

  it("never asks for Loans without loans:read", async () => {
    renderSignedInAs(["reports:read"], <App />);
    await screen.findByRole("navigation", { name: "Main" });
    const urls = vi.mocked(fetch).mock.calls.map(([input]) => input.toString());
    expect(urls.some((u) => u.includes("/loans"))).toBe(false);
  });

  it("shows the Loans tab only with loans:read", async () => {
    renderSignedInAs(["loans:read", "reports:read"], <App />);
    expect(await tabNames()).toEqual(["Loans", "Reports"]);
  });

  it("hides the Captures tab and never asks for Captures without captures:read", async () => {
    renderSignedInAs(["reports:read"], <App />);
    await screen.findByRole("navigation", { name: "Main" });
    expect(screen.queryByRole("button", { name: /Captures/ })).not.toBeInTheDocument();
    const urls = vi.mocked(fetch).mock.calls.map(([input]) => input.toString());
    expect(urls.some((u) => u.includes("/captures"))).toBe(false);
  });

  it("opens the first tab the User may see when the linked one is hidden", async () => {
    window.history.replaceState(null, "", "#accounts");
    renderSignedInAs(["reports:read"], <App />);
    expect(await screen.findByRole("heading", { name: "Balance sheet report" })).toBeInTheDocument();
    expect(window.location.hash).toBe("#reports");
  });

  it("does not load accounts or parties without their read", async () => {
    renderSignedInAs(["reports:read"], <App />);
    await screen.findByRole("navigation", { name: "Main" });
    const urls = vi.mocked(fetch).mock.calls.map(([input]) => input.toString());
    expect(urls.some((u) => u.endsWith("/accounts") || u.endsWith("/parties"))).toBe(false);
  });
});

describe("Permission-aware Configuration", () => {
  async function openConfiguration(permissions: string[]) {
    renderSignedInAs(permissions, <App />);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Configuration" }));
  }

  it("an Administrator sees Users, Roles and API keys and editable Security settings", async () => {
    await openConfiguration(ADMINISTRATOR);
    expect(await screen.findByRole("heading", { name: "Users" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Roles" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "API keys" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Save security settings" })).toBeInTheDocument();
  });

  it("a Bookkeeper sees Security settings read-only, and no Users, Roles or API keys", async () => {
    await openConfiguration(BOOKKEEPER);
    expect(await screen.findByLabelText("Minimum password length (8–128)")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save security settings" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Users" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Roles" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "API keys" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Restore from backup…" })).not.toBeInTheDocument();
  });

  it("hides Security settings without their read", async () => {
    await openConfiguration(["ledger-settings:read"]);
    expect(await screen.findByRole("heading", { name: "Configuration" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Security settings" })).not.toBeInTheDocument();
  });
});

describe("User menu", () => {
  it("opens My API keys as a page, not a dialog, and keeps it on reload", async () => {
    const user = userEvent.setup();
    const { unmount } = renderSignedInAs(ADMINISTRATOR, <App />);
    await user.click(await screen.findByRole("button", { name: "pat" }));
    await user.click(screen.getByRole("menuitem", { name: "My API keys" }));
    expect(await screen.findByRole("heading", { name: "My API keys" })).toBeInTheDocument();
    expect(await screen.findByRole("form", { name: "New API key" })).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    expect(window.location.hash).toBe("#api_keys");
    unmount();

    renderSignedInAs(ADMINISTRATOR, <App />);
    expect(await screen.findByRole("heading", { name: "My API keys" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cheques" }));
    expect(screen.queryByRole("heading", { name: "My API keys" })).not.toBeInTheDocument();
  });

  it("does not open My API keys from the link without api-keys:create", async () => {
    window.history.replaceState(null, "", "/#api_keys");
    renderSignedInAs(VIEWER, <App />);
    await screen.findByRole("navigation", { name: "Main" });
    expect(screen.queryByRole("heading", { name: "My API keys" })).not.toBeInTheDocument();
    expect(window.location.hash).toBe("#accounts");
  });

  it("closes when the User clicks outside it, such as on a tab", async () => {
    const user = userEvent.setup();
    renderSignedInAs(ADMINISTRATOR, <App />);
    await user.click(await screen.findByRole("button", { name: "pat" }));
    expect(screen.getByRole("menu")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cheques" }));
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "pat" }));
    await user.click(screen.getByRole("heading", { name: "TallyBadger" }));
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  });

  it("stays open for clicks inside it and closes on Escape", async () => {
    const user = userEvent.setup();
    renderSignedInAs(ADMINISTRATOR, <App />);
    await user.click(await screen.findByRole("button", { name: "pat" }));
    await user.click(screen.getByRole("menu"));
    expect(screen.getByRole("menu")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  });
});
