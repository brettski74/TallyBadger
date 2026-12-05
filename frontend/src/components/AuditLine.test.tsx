import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AuditLine, auditText } from "./AuditLine";

describe("AuditLine", () => {
  it("names the API key when one was used and omits it for a Session", () => {
    const text = auditText({
      created_by: "alice",
      created_via: null,
      created_at: "2026-05-01T10:00:00Z",
      updated_by: "bob",
      updated_via: "phone",
      updated_at: "2026-05-02T10:00:00Z",
    });
    expect(text).toMatch(/^Created by alice on .+ · Updated by bob via phone on .+$/);
    expect(text).not.toMatch(/alice via/);
  });

  it("shows — for a record that has no timestamps", () => {
    render(<AuditLine record={{ created_by: "system", updated_by: "system", created_at: null, updated_at: null }} />);
    expect(screen.getByTestId("audit-line")).toHaveTextContent("Created by system on — · Updated by system on —");
  });

  it("renders nothing without a record", () => {
    const { container } = render(<AuditLine record={null} />);
    expect(container).toBeEmptyDOMElement();
  });
});
