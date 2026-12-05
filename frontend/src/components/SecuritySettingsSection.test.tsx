import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SecuritySettingsSection } from "./SecuritySettingsSection";

const DEFAULTS = {
  password_min_length: 12,
  password_history: 3,
  password_attacker: "identity-thief",
  password_crack_time: "3y",
  session_idle_timeout: "8h",
  session_max_lifetime: "7d",
  password_required_log10: 11.976,
};

function serve(patch: (body: Record<string, unknown>) => { status: number; body: unknown }) {
  const patches: Record<string, unknown>[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      expect(new URL(String(input), "http://localhost").pathname).toBe("/security-settings");
      if (init?.method === "PATCH") {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        patches.push(body);
        const reply = patch(body);
        return new Response(JSON.stringify(reply.body), { status: reply.status });
      }
      return new Response(JSON.stringify(DEFAULTS), { status: 200 });
    }),
  );
  return patches;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SecuritySettingsSection", () => {
  it("shows the current settings and the guesses they require", async () => {
    serve(() => ({ status: 500, body: {} }));
    render(<SecuritySettingsSection />);
    expect(await screen.findByLabelText(/Minimum password length/)).toHaveValue(12);
    expect(screen.getByLabelText(/Password history/)).toHaveValue(3);
    expect(screen.getByLabelText("Attacker")).toHaveValue("identity-thief");
    expect(screen.getByRole("option", { name: "government (1,000,000,000 guesses/s)" })).toBeInTheDocument();
    expect(screen.getByLabelText("Crack time")).toHaveValue("3y");
    expect(screen.getByLabelText(/Session idle timeout/)).toHaveValue("8h");
    expect(screen.getByLabelText(/Session max lifetime/)).toHaveValue("7d");
    expect(screen.getByTestId("required-guesses")).toHaveTextContent("1012.0");
  });

  it("saves changes and shows the new threshold", async () => {
    const patches = serve((body) => ({
      status: 200, body: { ...DEFAULTS, ...body, password_required_log10: 18.499 },
    }));
    render(<SecuritySettingsSection />);
    fireEvent.change(await screen.findByLabelText("Attacker"), { target: { value: "government" } });
    fireEvent.change(screen.getByLabelText("Crack time"), { target: { value: "100y" } });
    fireEvent.change(screen.getByLabelText(/Session idle timeout/), { target: { value: "30m" } });
    fireEvent.click(screen.getByRole("button", { name: "Save security settings" }));

    expect(await screen.findByRole("status")).toHaveTextContent("Security settings saved.");
    expect(patches[0]).toMatchObject({
      password_attacker: "government", password_crack_time: "100y", session_idle_timeout: "30m",
    });
    expect(screen.getByTestId("required-guesses")).toHaveTextContent("1018.5");
  });

  it("shows why the server refused a change", async () => {
    serve(() => ({
      status: 422,
      body: { detail: "session_max_lifetime must be at least session_idle_timeout and at most 365d." },
    }));
    render(<SecuritySettingsSection />);
    fireEvent.change(await screen.findByLabelText(/Session max lifetime/), { target: { value: "1h" } });
    fireEvent.change(screen.getByLabelText(/Session idle timeout/), { target: { value: "2h" } });
    fireEvent.click(screen.getByRole("button", { name: "Save security settings" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "session_max_lifetime must be at least session_idle_timeout and at most 365d.",
    );
    await waitFor(() => expect(screen.queryByRole("status")).not.toBeInTheDocument());
  });

  it("saves with Ctrl+S", async () => {
    const patches = serve((body) => ({ status: 200, body: { ...DEFAULTS, ...body } }));
    render(<SecuritySettingsSection />);
    fireEvent.change(await screen.findByLabelText("Crack time"), { target: { value: "10y" } });
    fireEvent.keyDown(document, { key: "s", ctrlKey: true });
    expect(await screen.findByRole("status")).toHaveTextContent("Security settings saved.");
    expect(patches[0]).toMatchObject({ password_crack_time: "10y" });
  });

  it("discards unsaved changes with Ctrl+Shift+D", async () => {
    const patches = serve(() => ({ status: 500, body: {} }));
    render(<SecuritySettingsSection />);
    fireEvent.change(await screen.findByLabelText("Crack time"), { target: { value: "10y" } });
    fireEvent.keyDown(document, { key: "D", ctrlKey: true, shiftKey: true });
    expect(screen.getByLabelText("Crack time")).toHaveValue("3y");
    expect(patches).toEqual([]);
  });
});
