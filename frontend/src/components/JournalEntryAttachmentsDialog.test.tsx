import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

import { JournalEntryAttachmentsDialog } from "./JournalEntryAttachmentsDialog";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("JournalEntryAttachmentsDialog", () => {
  it("shows who added each attachment", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/journal-entries/3/attachments")) {
        return new Response(
          JSON.stringify([
            {
              id: 1,
              summary: "Receipt",
              external_reference: null,
              mime_type: "application/pdf",
              original_filename: "receipt.pdf",
              created_at: "2026-04-01T00:00:00Z",
              updated_at: "2026-04-01T00:00:00Z",
              created_by: "alice",
              created_via: "phone",
              updated_by: "alice",
              updated_via: "phone",
            },
          ]),
          { status: 200 },
        );
      }
      return new Response("{}", { status: 200 });
    });

    render(<JournalEntryAttachmentsDialog entryId={3} onDismiss={vi.fn()} />);

    expect(await screen.findByText("Receipt")).toBeInTheDocument();
    expect(screen.getByTestId("audit-line")).toHaveTextContent(
      /^Created by alice via phone on .+ · Updated by alice via phone on .+$/,
    );
  });
});
