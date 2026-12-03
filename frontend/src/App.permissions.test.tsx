import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, within } from "@testing-library/react";

import App from "./App";
import { ADMINISTRATOR, BOOKKEEPER, VIEWER, renderSignedInAs } from "./test/signedInAs";

const ALL_TABS = [
  "Accounts", "Journal entries", "Cheques", "Parties", "Accrual plans",
  "Configuration", "Settlements", "Import rules", "CSV import", "Reports",
];

beforeEach(() => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    if (input.toString().endsWith("/health")) {
      return Response.json({ release: "dev", instance_name: "Test", instance_kind: "prod" });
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
