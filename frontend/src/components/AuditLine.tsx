import type { AuditFields } from "../api/audit";

function part(verb: string, by: string | undefined, via: string | null | undefined, at: string | null | undefined): string {
  const when = at ? new Date(at).toLocaleString() : "—";
  return `${verb} by ${by ?? "system"}${via ? ` via ${via}` : ""} on ${when}`;
}

/** "Created by X[ via K] on D · Updated by …" for an audited record. */
export function auditText(record: AuditFields): string {
  return `${part("Created", record.created_by, record.created_via, record.created_at)} · ${part(
    "Updated",
    record.updated_by,
    record.updated_via,
    record.updated_at,
  )}`;
}

export function AuditLine({ record }: { record: AuditFields | null | undefined }) {
  if (!record) {
    return null;
  }
  return (
    <p className="muted audit-line" data-testid="audit-line">
      {auditText(record)}
    </p>
  );
}
