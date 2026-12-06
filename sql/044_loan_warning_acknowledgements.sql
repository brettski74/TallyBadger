-- Loan warning acknowledgements (#386): warnings are worked out live and never stored; only the
-- owner's acknowledgement of one is, by Loan and warning key (kind plus the date it concerns).

CREATE TABLE IF NOT EXISTS loan_warning_acknowledgements (
  id            BIGSERIAL PRIMARY KEY,
  loan_id       BIGINT NOT NULL REFERENCES loans(id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE,
  warning_kind  TEXT NOT NULL,
  warning_date  DATE NOT NULL,
  created_by    TEXT NOT NULL,
  created_via   TEXT,
  created_at    TIMESTAMPTZ,
  updated_by    TEXT NOT NULL,
  updated_via   TEXT,
  updated_at    TIMESTAMPTZ,
  CONSTRAINT uq_loan_warning_acknowledgements_key UNIQUE (loan_id, warning_kind, warning_date),
  CONSTRAINT chk_loan_warning_acknowledgements_kind CHECK (warning_kind IN (
    'missed_payment', 'short_payment', 'prepayment', 'payment_below_interest', 'matured_with_balance'))
);

DROP TRIGGER IF EXISTS loan_warning_acknowledgements_audit_fields ON loan_warning_acknowledgements;
CREATE TRIGGER loan_warning_acknowledgements_audit_fields
  BEFORE INSERT OR UPDATE ON loan_warning_acknowledgements
  FOR EACH ROW EXECUTE FUNCTION tallybadger_stamp_audit_fields();

INSERT INTO schema_migrations (version) VALUES ('044_loan_warning_acknowledgements')
ON CONFLICT DO NOTHING;
