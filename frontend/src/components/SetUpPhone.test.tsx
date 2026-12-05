import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { renderSignedInAs } from "../test/signedInAs";
import { SetUpPhone } from "./SetUpPhone";

const qr = vi.hoisted(() => ({ encoded: [] as string[] }));
vi.mock("qrcode", () => ({
  default: {
    toString: async (text: string) => {
      qr.encoded.push(text);
      return `<svg xmlns="http://www.w3.org/2000/svg"><title>${text.length}</title></svg>`;
    },
  },
}));

const FINGERPRINT = "cd".repeat(32);
const SECRET = "tb_0123456789abcdef_" + "B".repeat(43);

interface Call { method: string; path: string; body: unknown }

function mockApi(opts: { version?: "present" | "missing" | "error"; fingerprint?: string | null; keyFails?: boolean } = {}) {
  const calls: Call[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(String(input), "http://test");
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    calls.push({ method, path: url.pathname, body });
    if (url.pathname.endsWith("/companion-app/version")) {
      if (opts.version === "missing") return new Response("{}", { status: 404 });
      if (opts.version === "error") return new Response("{}", { status: 500 });
      return Response.json({ version_name: "1.4.0", version_code: 14 });
    }
    if (url.pathname.endsWith("/api-keys") && method === "POST") {
      if (opts.keyFails) return Response.json({ detail: "Role does not grant parties:read" }, { status: 403 });
      return Response.json({
        id: 5, name: body.name, username: "pat", permissions: body.permissions, is_system: false,
        created_at: "2026-04-01T00:00:00Z", last_used_at: null, expires_at: null, revoked_at: null,
        secret: SECRET,
        public_key_sha256: opts.fingerprint === undefined ? FINGERPRINT : opts.fingerprint,
      }, { status: 201 });
    }
    return new Response("{}", { status: 404 });
  });
  return calls;
}

afterEach(() => {
  vi.restoreAllMocks();
  qr.encoded.length = 0;
});

function show(collapsed = false) {
  renderSignedInAs(["captures:create"], <SetUpPhone collapsed={collapsed} />);
}

describe("SetUpPhone", () => {
  it("shows a QR encoding the APK URL, the version and the certificate warning", async () => {
    mockApi();
    show();
    expect(await screen.findByText(/version 1\.4\.0/i)).toBeInTheDocument();
    await waitFor(() => expect(qr.encoded.some((t) => t.endsWith("/companion-app/apk"))).toBe(true));
    expect(await screen.findByAltText("Companion app download QR code")).toBeInTheDocument();
    expect(screen.getByText(/self-signed certificate/i)).toBeInTheDocument();
    expect(screen.getByText(/allow installs/i)).toBeInTheDocument();
  });

  it("explains there is no bundled app instead of a QR when the version is 404", async () => {
    mockApi({ version: "missing" });
    show();
    expect(await screen.findByText(/no bundled app/i)).toBeInTheDocument();
    expect(screen.queryByAltText("Companion app download QR code")).not.toBeInTheDocument();
  });

  it("shows a loading state and then an error when the version cannot be read", async () => {
    mockApi({ version: "error" });
    show();
    expect(screen.getByText("Checking for the Companion app…")).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent(/companion app/i);
  });

  it("creates a phone-preset key with an editable name and shows the pairing QR once", async () => {
    const calls = mockApi();
    show();
    const user = userEvent.setup();
    const name = await screen.findByLabelText("Key name");
    expect(name).toHaveValue("Phone (Companion app)");
    await user.clear(name);
    await user.type(name, "Pat's Pixel");
    await user.click(screen.getByRole("button", { name: "Pair phone" }));

    expect(await screen.findByAltText("Pairing QR code")).toBeInTheDocument();
    const post = calls.find((c) => c.method === "POST" && c.path.endsWith("/api-keys"))!;
    expect(post.body).toMatchObject({ name: "Pat's Pixel", permissions: ["captures:create", "accounts:read", "parties:read"] });
    const payload = JSON.parse(qr.encoded.find((t) => t.includes(SECRET))!);
    expect(payload).toMatchObject({ v: 2, key: SECRET, sha256: FINGERPRINT });
    expect(payload.url).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.queryByAltText("Pairing QR code")).not.toBeInTheDocument();
    expect(screen.queryByText(SECRET)).not.toBeInTheDocument();
  });

  it("shows the no-fingerprint note instead of a pairing QR when the Instance serves no certificate", async () => {
    mockApi({ fingerprint: null });
    show();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Pair phone" }));
    expect(await screen.findByText(/No pairing QR/)).toBeInTheDocument();
    expect(screen.queryByAltText("Pairing QR code")).not.toBeInTheDocument();
  });

  it("shows the server's error when the key cannot be created", async () => {
    mockApi({ keyFails: true });
    show();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Pair phone" }));
    expect(await screen.findByText("Role does not grant parties:read")).toBeInTheDocument();
  });

  it("starts collapsed when told to, and opens on request", async () => {
    mockApi();
    show(true);
    const user = userEvent.setup();
    const toggle = screen.getByRole("button", { name: /Set up phone/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("button", { name: "Pair phone" })).not.toBeInTheDocument();
    await user.click(toggle);
    expect(await screen.findByRole("button", { name: "Pair phone" })).toBeInTheDocument();
  });
});
