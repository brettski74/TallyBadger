import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import App from "./App";

afterEach(() => {
  vi.restoreAllMocks();
});

function mockFetchImplementation(handlers: Array<(input: RequestInfo | URL, init?: RequestInit) => Response>) {
  let call = 0;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (input.toString().endsWith("/health")) {
      return Response.json({ release: "dev", instance_name: "Test", instance_kind: "prod" });
    }
    if (input.toString().endsWith("/security-settings")) {
      return Response.json({
        password_min_length: 12, password_history: 3, password_attacker: "identity-thief",
        password_crack_time: "3y", session_idle_timeout: "8h", session_max_lifetime: "7d",
        password_required_log10: 11.976,
      });
    }
    if (input.toString().includes("/captures")) {
      return Response.json({ captures: [], pending_count: 0 });
    }
    if (input.toString().endsWith("/loans")) {
      return Response.json({ loans: [], loans_with_warnings: 0 });
    }
    const handler = handlers[Math.min(call, handlers.length - 1)];
    call += 1;
    return handler(input, init);
  });
}

describe("App", () => {
  it.each([
    { kind: "uat", release: "pr-295", name: "Kitchen UAT" },
    { kind: "prod", release: "20261130-0637", name: "Kitchen Prod" },
  ])("shows the release and pins the warning above every tab only on UAT ($kind)", async ({ kind, release, name }) => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = input.toString();
      if (url.endsWith("/health")) {
        return Response.json({ status: "ok", app: "TallyBadger", release, instance_name: name, instance_kind: kind });
      }
      if (url.endsWith("/accounts") || url.endsWith("/parties")) {
        return Response.json([]);
      }
      return new Response("not mocked", { status: 404 });
    });

    render(<App />);

    expect(await screen.findByText(`Release ${release}`)).toBeInTheDocument();
    if (kind === "uat") {
      const warning = screen.getByText(`UAT instance: ${name}, not your real books`);
      expect(warning).toHaveAttribute("role", "alert");
      expect(warning.nextElementSibling).toBe(screen.getByRole("banner"));

      const user = userEvent.setup();
      const tabs = within(screen.getByRole("navigation", { name: "Main" })).getAllByRole("button");
      for (const tab of tabs) {
        await user.click(tab);
        expect(warning).toBeVisible();
      }
    } else {
      expect(screen.queryByText(/^UAT instance:/)).not.toBeInTheDocument();
      expect(screen.queryByText(name)).not.toBeInTheDocument();
    }
  });

  it.each(["http error", "network error", "incomplete identity"])(
    "warns when /health cannot confirm the Instance (%s)",
    async (failure) => {
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        if (input.toString().endsWith("/health")) {
          if (failure === "network error") throw new TypeError("Failed to fetch");
          if (failure === "incomplete identity") return Response.json({ status: "ok" });
          return new Response("Service unavailable", { status: 503 });
        }
        return Response.json([]);
      });

      render(<App />);

      const warning = await screen.findByRole("alert");
      expect(warning).toHaveTextContent("Can't confirm which instance this is");
      expect(warning.nextElementSibling).toBe(screen.getByRole("banner"));
    },
  );

  it("renders account list from API", async () => {
    mockFetchImplementation([
      () =>
        new Response(
          JSON.stringify([
            {
              id: 1,
              name: "Cash",
              type: "asset",
              is_active: true,
              created_at: "2026-04-01T00:00:00Z",
              updated_at: "2026-04-01T00:00:00Z",
            },
          ]),
          { status: 200 },
        ),
      () => new Response(JSON.stringify([]), { status: 200 }),
    ]);

    render(<App />);

    expect(await screen.findByText("Cash")).toBeInTheDocument();
    expect(screen.getByText("active")).toBeInTheDocument();
  });

  it("creates an account successfully", async () => {
    mockFetchImplementation([
      () => new Response(JSON.stringify([]), { status: 200 }),
      () => new Response(JSON.stringify([]), { status: 200 }),
      (_input, init) => {
        expect(init?.method).toBe("POST");
        return new Response(
          JSON.stringify({
            id: 2,
            name: "Repairs Expense",
            type: "expense",
            is_active: true,
            created_at: "2026-04-01T00:00:00Z",
            updated_at: "2026-04-01T00:00:00Z",
          }),
          { status: 201 },
        );
      },
    ]);

    render(<App />);

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /Create account/i }));
    await user.type(screen.getByLabelText("New account name"), "Repairs Expense");
    await user.selectOptions(screen.getByLabelText("New account type"), "expense");
    await user.click(screen.getByRole("button", { name: /Save new account \(Ctrl\+S\)|Save new account \(⌘\+S\)/ }));

    expect(await screen.findByText("Repairs Expense")).toBeInTheDocument();
  });

  it("shows duplicate-name API error", async () => {
    mockFetchImplementation([
      () => new Response(JSON.stringify([]), { status: 200 }),
      () => new Response(JSON.stringify([]), { status: 200 }),
      () => new Response(JSON.stringify({ detail: "account name already exists" }), { status: 409 }),
    ]);

    render(<App />);

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /Create account/i }));
    await user.type(screen.getByLabelText("New account name"), "Cash");
    await user.click(screen.getByRole("button", { name: /Save new account \(Ctrl\+S\)|Save new account \(⌘\+S\)/ }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("account name already exists");
    });
  });

  it("shows parties tab with loaded parties", async () => {
    const acme = {
      id: 1,
      name: "Acme Yard Maintenance",
      role: "customer",
      is_active: true,
      match_patterns: [],
      created_at: "2026-04-01T00:00:00Z",
      updated_at: "2026-04-01T00:00:00Z",
    };
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/accounts")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("subtype-suggestions")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/parties")) {
        return new Response(JSON.stringify([acme]), { status: 200 });
      }
      return new Response("not mocked", { status: 404 });
    });

    render(<App />);

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Parties" }));

    expect(await screen.findByRole("heading", { name: "Parties" })).toBeInTheDocument();
    expect(screen.getByText("Acme Yard Maintenance")).toBeInTheDocument();
  });

  it("shows accrual plans tab and loads plans list", async () => {
    mockFetchImplementation([
      () => new Response(JSON.stringify([]), { status: 200 }),
      () => new Response(JSON.stringify([]), { status: 200 }),
      () =>
        new Response(
          JSON.stringify({
            plans: [],
            filter_options: { party_ids: [], target_account_ids: [] },
          }),
          { status: 200 },
        ),
    ]);

    render(<App />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Accrual plans" }));

    expect(await screen.findByRole("heading", { name: "Accrual plans" })).toBeInTheDocument();
  });

  it("shows Import rules tab and loads rule set list", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/accounts")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/parties")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/import-rules/cel/rule-sets")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      return new Response("not mocked", { status: 404 });
    });

    render(<App />);

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Import rules" }));

    expect(await screen.findByRole("heading", { name: "Import rule sets (CEL)" })).toBeInTheDocument();
  });

  it("shows CSV import tab and loads template and rule set lists", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/accounts")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/parties")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.endsWith("/import-templates")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/import-rules/cel/rule-sets")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      return new Response("not mocked", { status: 404 });
    });

    render(<App />);

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "CSV import" }));

    expect(await screen.findByRole("heading", { name: "CSV import" })).toBeInTheDocument();
    expect(screen.getByLabelText("Import template")).toBeInTheDocument();
  });

  it("shows configuration tab and loads ledger settings", async () => {
    mockFetchImplementation([
      () => new Response(JSON.stringify([]), { status: 200 }),
      () => new Response(JSON.stringify([]), { status: 200 }),
      () =>
        new Response(
          JSON.stringify({
            accounts_receivable_account_id: null,
            accounts_payable_account_id: null,
            unearned_revenue_account_id: null,
            prepaid_expenses_account_id: null,
            unallocated_debits_account_id: null,
            unallocated_credits_account_id: null,
            updated_at: "2026-04-01T00:00:00Z",
          }),
          { status: 200 },
        ),
      () => new Response(JSON.stringify([]), { status: 200 }),
    ]);

    render(<App />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Configuration" }));

    expect(await screen.findByRole("heading", { name: "Configuration" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Save configuration/i })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Users" })).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Security settings" })).toBeInTheDocument();
  });

  it("shows settlements tab without account role form", async () => {
    mockFetchImplementation([
      () => new Response(JSON.stringify([]), { status: 200 }),
      () => new Response(JSON.stringify([]), { status: 200 }),
    ]);

    render(<App />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Settlements" }));

    expect(await screen.findByRole("heading", { name: "Settle obligations" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Settlement account roles" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Post settlement" })).toBeInTheDocument();
  });
});
