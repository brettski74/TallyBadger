import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { apiFetch } from "../api/http";
import { AuthGate } from "./AuthGate";
import { UserMenu } from "./UserMenu";

type Reply = { status: number; body?: unknown };
type Routes = Record<string, Reply | ((init?: RequestInit) => Reply)>;

const ALICE = { username: "alice", role: null, permissions: [], must_change_password: false };

function serve(routes: Routes) {
  const calls: { key: string; body?: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const key = `${init?.method ?? "GET"} ${new URL(String(input), "http://localhost").pathname}`;
      calls.push({ key, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const route = routes[key];
      const reply = typeof route === "function" ? route(init) : route ?? { status: 404 };
      return new Response(reply.body === undefined ? null : JSON.stringify(reply.body), { status: reply.status });
    }),
  );
  return calls;
}

function Books() {
  return (
    <div>
      <UserMenu />
      <p>Books at {window.location.hash}</p>
    </div>
  );
}

function signInAs(username: string, password: string) {
  fireEvent.change(screen.getByLabelText("Username"), { target: { value: username } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: password } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("AuthGate", () => {
  it("shows only how to create the first admin when no User exists", async () => {
    serve({ "GET /auth/me": { status: 401, body: { detail: "Sign in required.", users_exist: false } } });
    render(<AuthGate><Books /></AuthGate>);
    expect(await screen.findByText("tbad create-admin")).toBeInTheDocument();
    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument();
    expect(screen.queryByText(/Books at/)).not.toBeInTheDocument();
  });

  it("signs in and returns to the page that was asked for", async () => {
    window.history.replaceState(null, "", "/#journal");
    const calls = serve({
      "GET /auth/me": { status: 401, body: { detail: "Sign in required.", users_exist: true } },
      "POST /auth/login": (init) =>
        JSON.parse(String(init?.body)).password === "correct horse battery"
          ? { status: 200, body: ALICE }
          : { status: 401, body: { detail: "Invalid username or password." } },
    });
    render(<AuthGate><Books /></AuthGate>);
    await screen.findByLabelText("Username");
    expect(window.location.hash).toBe("#login?return=journal");

    signInAs("alice", "wrong");
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid username or password.");

    signInAs("alice", "correct horse battery");
    expect(await screen.findByText("Books at #journal")).toBeInTheDocument();
    expect(calls.filter((c) => c.key === "POST /auth/login").pop()?.body).toEqual({
      username: "alice", password: "correct horse battery",
    });
  });

  it("tells a throttled User how long to wait before signing in again", async () => {
    serve({
      "GET /auth/me": { status: 401, body: { detail: "Sign in required.", users_exist: true } },
      "POST /auth/login": { status: 429, body: { detail: "Too many failed sign-ins. Try again in 2 minutes." } },
    });
    render(<AuthGate><Books /></AuthGate>);
    await screen.findByLabelText("Username");
    signInAs("alice", "correct horse battery");
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many failed sign-ins. Try again in 2 minutes.");
    expect(screen.queryByText(/Books at/)).not.toBeInTheDocument();
  });

  it("sends a 401 from any API call to sign-in, keeping the page", async () => {
    window.history.replaceState(null, "", "/#reports");
    serve({ "GET /auth/me": { status: 200, body: ALICE }, "GET /accounts": { status: 401, body: {} } });
    render(<AuthGate><Books /></AuthGate>);
    await screen.findByText("Books at #reports");

    await apiFetch("/accounts");
    expect(await screen.findByLabelText("Username")).toBeInTheDocument();
    expect(window.location.hash).toBe("#login?return=reports");
  });

  it("makes a User with a temporary password choose a new one first, without asking for the used-up one", async () => {
    const calls = serve({
      "GET /auth/me": { status: 200, body: { ...ALICE, must_change_password: true } },
      "POST /auth/password": { status: 200, body: ALICE },
    });
    render(<AuthGate><Books /></AuthGate>);
    expect(await screen.findByRole("heading", { name: "Choose a new password" })).toBeInTheDocument();
    expect(screen.queryByText(/Books at/)).not.toBeInTheDocument();

    expect(screen.queryByLabelText("Current password")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/^New password/), { target: { value: "my own passphrase" } });
    fireEvent.change(screen.getByLabelText("Repeat new password"), { target: { value: "my own passphrase" } });
    fireEvent.click(screen.getByRole("button", { name: "Change password" }));

    expect(await screen.findByText(/Books at/)).toBeInTheDocument();
    expect(calls.find((c) => c.key === "POST /auth/password")?.body).toEqual({
      current_password: "", new_password: "my own passphrase",
    });
  });

  it("gives live feedback on the new password, with zxcvbn's warning and suggestions", async () => {
    const calls = serve({
      "GET /auth/me": { status: 200, body: { ...ALICE, must_change_password: true } },
      "POST /auth/password-check": (init) =>
        JSON.parse(String(init?.body)).password === "qwertyuiop"
          ? { status: 200, body: {
            acceptable: false, guesses_log10: 3.2, required_log10: 11.98,
            strength: "An identity thief might crack that password in less than a second. We need 3 years.",
            warning: "This is a top-10 common password.",
            suggestions: ["Add another word or two. Uncommon words are better."],
          } }
          : { status: 200, body: {
            acceptable: true, guesses_log10: 16.2, required_log10: 11.98,
            strength: "An identity thief might crack that password in 500,000 years. We need 3 years.",
            warning: "", suggestions: [],
          } },
    });
    render(<AuthGate><Books /></AuthGate>);
    fireEvent.change(await screen.findByLabelText(/^New password/), { target: { value: "qwertyuiop" } });
    const feedback = await screen.findByTestId("password-feedback");
    expect(feedback).toHaveTextContent(
      "Not acceptable yet — An identity thief might crack that password in less than a second. We need 3 years.",
    );
    expect(feedback).not.toHaveTextContent("guesses");
    expect(feedback).toHaveTextContent("This is a top-10 common password.");
    expect(feedback).toHaveTextContent("Add another word or two. Uncommon words are better.");

    fireEvent.change(screen.getByLabelText(/^New password/), { target: { value: "violet tractor 9 orbits" } });
    await waitFor(() => expect(screen.getByTestId("password-feedback")).toHaveTextContent(
      "Acceptable password — An identity thief might crack that password in 500,000 years. We need 3 years.",
    ));
    expect(screen.queryByText("This is a top-10 common password.")).not.toBeInTheDocument();
    expect(calls.filter((c) => c.key === "POST /auth/password-check").map((c) => c.body)).toEqual([
      { password: "qwertyuiop" }, { password: "violet tractor 9 orbits" },
    ]);
  });

  it("gives the same live feedback in the header's Change password dialog", async () => {
    serve({
      "GET /auth/me": { status: 200, body: ALICE },
      "POST /auth/password-check": { status: 200, body: {
        acceptable: false, guesses_log10: 8.1, required_log10: 11.98,
        strength: "An identity thief might crack that password in 3.2 days. We need 3 years.",
        warning: "", suggestions: ["Avoid years that are associated with you."],
      } },
    });
    render(<AuthGate><Books /></AuthGate>);
    fireEvent.click(await screen.findByRole("button", { name: "alice" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Change password" }));
    fireEvent.change(screen.getByLabelText(/^New password/), { target: { value: "alice2026alice" } });
    const feedback = await screen.findByTestId("password-feedback");
    expect(feedback).toHaveTextContent("Not acceptable yet");
    expect(feedback).toHaveTextContent("Avoid years that are associated with you.");
  });

  it("refuses mismatched new passwords without calling the API", async () => {
    const calls = serve({ "GET /auth/me": { status: 200, body: { ...ALICE, must_change_password: true } } });
    render(<AuthGate><Books /></AuthGate>);
    await screen.findByLabelText(/^New password/);
    fireEvent.change(screen.getByLabelText(/^New password/), { target: { value: "my own passphrase" } });
    fireEvent.change(screen.getByLabelText("Repeat new password"), { target: { value: "my own passphrasE" } });
    fireEvent.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The new passwords do not match.");
    expect(calls.some((c) => c.key === "POST /auth/password")).toBe(false);
  });

  it("shows the User in the header with Change password and Sign out", async () => {
    const calls = serve({
      "GET /auth/me": { status: 200, body: ALICE },
      "POST /auth/logout": { status: 204 },
    });
    render(<AuthGate><Books /></AuthGate>);
    fireEvent.click(await screen.findByRole("button", { name: "alice" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Change password" }));
    expect(screen.getByRole("dialog", { name: "Change password" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    fireEvent.click(screen.getByRole("button", { name: "alice" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Sign out" }));
    expect(await screen.findByLabelText("Username")).toBeInTheDocument();
    expect(calls.some((c) => c.key === "POST /auth/logout")).toBe(true);
  });
});
