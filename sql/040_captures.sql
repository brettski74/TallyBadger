-- Captures (#364, ADR-0006): a phone upload is stored on the Instance first, then posted as a Bill.
-- `client_id` is generated on the phone and makes a retried upload idempotent. The document is
-- cleared once the Capture is posted or discarded; the record stays so a repeated upload and the
-- phone's history keep working. Audit fields follow ADR-0003.

CREATE TABLE IF NOT EXISTS captures (
  id                  BIGSERIAL PRIMARY KEY,
  client_id           UUID NOT NULL UNIQUE,
  party_id            BIGINT REFERENCES parties(id),
  party_name          TEXT,
  expense_account_id  BIGINT NOT NULL REFERENCES accounts(id),
  amount              NUMERIC(18, 2) NOT NULL CHECK (amount > 0),
  bill_date           DATE NOT NULL,
  due_date            DATE,
  summary             TEXT NOT NULL CHECK (BTRIM(summary) <> ''),
  external_reference  TEXT,
  payment_kind        TEXT NOT NULL CHECK (payment_kind IN ('unpaid', 'card_or_transfer', 'cash')),
  cash_account_id     BIGINT REFERENCES accounts(id),
  captured_at         TIMESTAMPTZ NOT NULL,
  document            BYTEA,
  mime_type           TEXT NOT NULL,
  page_count          INTEGER CHECK (page_count > 0),
  status              TEXT NOT NULL CHECK (status IN ('pending_review', 'posted', 'discarded')),
  review_reasons      JSONB NOT NULL DEFAULT '[]'::jsonb,
  accrual_plan_id     BIGINT REFERENCES accrual_plans(id) ON DELETE SET NULL,
  journal_entry_id    BIGINT REFERENCES journal_entries(id) ON DELETE SET NULL,
  settlement_entry_id BIGINT REFERENCES journal_entries(id) ON DELETE SET NULL,
  merged_entry_id     BIGINT REFERENCES journal_entries(id) ON DELETE SET NULL,
  uploaded_by         TEXT NOT NULL,
  uploaded_via        TEXT,
  discard_reason      TEXT,
  created_by          TEXT NOT NULL,
  created_via         TEXT,
  created_at          TIMESTAMPTZ,
  updated_by          TEXT NOT NULL,
  updated_via         TEXT,
  updated_at          TIMESTAMPTZ,
  CONSTRAINT chk_captures_document_while_pending CHECK (status <> 'pending_review' OR document IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS idx_captures_status ON captures(status);
CREATE INDEX IF NOT EXISTS idx_captures_uploaded_by ON captures(uploaded_by);

DROP TRIGGER IF EXISTS captures_audit_fields ON captures;
CREATE TRIGGER captures_audit_fields
  BEFORE INSERT OR UPDATE ON captures
  FOR EACH ROW EXECUTE FUNCTION tallybadger_stamp_audit_fields();

-- Built-in Roles (#114): Administrator and Bookkeeper get all three; Viewer reads.
INSERT INTO role_permissions (role_id, permission)
SELECT r.id, seed.permission
FROM (VALUES
  ('Administrator', 'captures:create'),
  ('Administrator', 'captures:read'),
  ('Administrator', 'captures:review'),
  ('Bookkeeper', 'captures:create'),
  ('Bookkeeper', 'captures:read'),
  ('Bookkeeper', 'captures:review'),
  ('Viewer', 'captures:read')
) AS seed(role_name, permission)
JOIN roles r ON r.name = seed.role_name
ON CONFLICT DO NOTHING;

INSERT INTO schema_migrations (version) VALUES ('040_captures')
ON CONFLICT DO NOTHING;
