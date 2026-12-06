-- Loans (#378, #380, ADR-0007): a Loan's terms, its dated rate and payment changes, and its
-- Loan reconciliations. A Loan owns its liability account over (start_date, end], where end is
-- the payout date or else the maturity date: the start day itself is before the Loan (its
-- opening reconciliation freezes it), and the day of maturity belongs to the maturing Loan, so
-- a Renewal on the same account, starting on that day, covers only the days after it.
-- Status is not stored: matured and paid out are derived from the dates.
-- Rates are nominal annual percentages. Audit fields follow ADR-0003.

CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE IF NOT EXISTS loans (
  id                         BIGSERIAL PRIMARY KEY,
  name                       TEXT NOT NULL CHECK (BTRIM(name) <> ''),
  lender_party_id            BIGINT NOT NULL REFERENCES parties(id) DEFERRABLE INITIALLY IMMEDIATE,
  liability_account_id       BIGINT NOT NULL REFERENCES accounts(id) DEFERRABLE INITIALLY IMMEDIATE,
  interest_account_id        BIGINT NOT NULL REFERENCES accounts(id) DEFERRABLE INITIALLY IMMEDIATE,
  start_date                 DATE NOT NULL,
  advance_date               DATE,
  original_principal         NUMERIC(18, 2) CHECK (original_principal > 0),
  interest_adjustment_date   DATE,
  interest_adjustment_mode   TEXT CHECK (interest_adjustment_mode IN ('separate', 'deducted_from_advance')),
  maturity_date              DATE NOT NULL,
  amortization_months        INTEGER NOT NULL CHECK (amortization_months > 0),
  compounding                TEXT NOT NULL DEFAULT 'semi_annual'
                               CHECK (compounding IN ('monthly', 'semi_annual', 'annual')),
  payment_frequency          TEXT NOT NULL CHECK (payment_frequency IN (
                               'monthly', 'semi_monthly', 'fortnightly', 'weekly',
                               'accelerated_fortnightly', 'accelerated_weekly')),
  first_payment_date         DATE NOT NULL,
  second_payment_day         INTEGER CHECK (second_payment_day BETWEEN 1 AND 31),
  rate_change_policy         TEXT NOT NULL DEFAULT 'held' CHECK (rate_change_policy IN ('held', 'recalculated')),
  grace_days                 INTEGER NOT NULL DEFAULT 5 CHECK (grace_days >= 0),
  predecessor_loan_id        BIGINT REFERENCES loans(id) DEFERRABLE INITIALLY IMMEDIATE,
  payout_date                DATE,
  created_by                 TEXT NOT NULL,
  created_via                TEXT,
  created_at                 TIMESTAMPTZ,
  updated_by                 TEXT NOT NULL,
  updated_via                TEXT,
  updated_at                 TIMESTAMPTZ,
  CONSTRAINT chk_loans_maturity_after_start CHECK (maturity_date > start_date),
  CONSTRAINT chk_loans_first_payment_after_start CHECK (first_payment_date > start_date),
  CONSTRAINT chk_loans_advance_not_after_start CHECK (advance_date IS NULL OR advance_date <= start_date),
  CONSTRAINT chk_loans_interest_adjustment CHECK (
    (interest_adjustment_date IS NULL) = (interest_adjustment_mode IS NULL)
    AND (interest_adjustment_date IS NULL
         OR (interest_adjustment_date > start_date AND interest_adjustment_date < first_payment_date))
  ),
  CONSTRAINT chk_loans_second_payment_day CHECK (
    (payment_frequency = 'semi_monthly') = (second_payment_day IS NOT NULL)
  ),
  CONSTRAINT chk_loans_payout_in_range CHECK (
    payout_date IS NULL OR (payout_date > start_date AND payout_date <= maturity_date)
  ),
  CONSTRAINT chk_loans_accounts_differ CHECK (liability_account_id <> interest_account_id)
);

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'excl_loans_liability_account_dates') THEN
    ALTER TABLE loans ADD CONSTRAINT excl_loans_liability_account_dates EXCLUDE USING gist (
      liability_account_id WITH =,
      daterange(start_date, COALESCE(payout_date, maturity_date), '(]') WITH &&
    );
  END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_loans_interest_account_id ON loans(interest_account_id);
CREATE INDEX IF NOT EXISTS idx_loans_lender_party_id ON loans(lender_party_id);

DROP TRIGGER IF EXISTS loans_audit_fields ON loans;
CREATE TRIGGER loans_audit_fields
  BEFORE INSERT OR UPDATE ON loans
  FOR EACH ROW EXECUTE FUNCTION tallybadger_stamp_audit_fields();

-- A dated rate change, payment change, or both. The opening rate and payment are the change
-- dated the Loan's start date.
CREATE TABLE IF NOT EXISTS loan_changes (
  id              BIGSERIAL PRIMARY KEY,
  loan_id         BIGINT NOT NULL REFERENCES loans(id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE,
  effective_date  DATE NOT NULL,
  annual_rate     NUMERIC(9, 6) CHECK (annual_rate >= 0),
  payment         NUMERIC(18, 2) CHECK (payment > 0),
  created_by      TEXT NOT NULL,
  created_via     TEXT,
  created_at      TIMESTAMPTZ,
  updated_by      TEXT NOT NULL,
  updated_via     TEXT,
  updated_at      TIMESTAMPTZ,
  CONSTRAINT chk_loan_changes_something CHECK (annual_rate IS NOT NULL OR payment IS NOT NULL),
  CONSTRAINT uq_loan_changes_date UNIQUE (loan_id, effective_date)
);

DROP TRIGGER IF EXISTS loan_changes_audit_fields ON loan_changes;
CREATE TRIGGER loan_changes_audit_fields
  BEFORE INSERT OR UPDATE ON loan_changes
  FOR EACH ROW EXECUTE FUNCTION tallybadger_stamp_audit_fields();

-- The lender's balance on a date, accepted as the truth; the adjustment entry (if any) makes
-- the Loan account agree with it. The opening reconciliation is dated the start date.
CREATE TABLE IF NOT EXISTS loan_reconciliations (
  id                     BIGSERIAL PRIMARY KEY,
  loan_id                BIGINT NOT NULL REFERENCES loans(id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE,
  reconciled_on          DATE NOT NULL,
  lender_balance         NUMERIC(18, 2) NOT NULL,
  adjustment_amount      NUMERIC(18, 2) NOT NULL DEFAULT 0,
  adjustment_account_id  BIGINT REFERENCES accounts(id) DEFERRABLE INITIALLY IMMEDIATE,
  adjustment_entry_id    BIGINT REFERENCES journal_entries(id) DEFERRABLE INITIALLY IMMEDIATE,
  created_by             TEXT NOT NULL,
  created_via            TEXT,
  created_at             TIMESTAMPTZ,
  updated_by             TEXT NOT NULL,
  updated_via            TEXT,
  updated_at             TIMESTAMPTZ,
  CONSTRAINT uq_loan_reconciliations_date UNIQUE (loan_id, reconciled_on),
  CONSTRAINT chk_loan_reconciliations_adjustment CHECK (
    (adjustment_amount = 0) = (adjustment_entry_id IS NULL)
    AND (adjustment_amount = 0 OR adjustment_account_id IS NOT NULL)
  )
);

CREATE INDEX IF NOT EXISTS idx_loan_reconciliations_entry ON loan_reconciliations(adjustment_entry_id);

DROP TRIGGER IF EXISTS loan_reconciliations_audit_fields ON loan_reconciliations;
CREATE TRIGGER loan_reconciliations_audit_fields
  BEFORE INSERT OR UPDATE ON loan_reconciliations
  FOR EACH ROW EXECUTE FUNCTION tallybadger_stamp_audit_fields();

-- Built-in Roles: Administrator and Bookkeeper get both; Viewer reads.
INSERT INTO role_permissions (role_id, permission)
SELECT r.id, seed.permission
FROM (VALUES
  ('Administrator', 'loans:read'),
  ('Administrator', 'loans:manage'),
  ('Bookkeeper', 'loans:read'),
  ('Bookkeeper', 'loans:manage'),
  ('Viewer', 'loans:read')
) AS seed(role_name, permission)
JOIN roles r ON r.name = seed.role_name
ON CONFLICT DO NOTHING;

INSERT INTO schema_migrations (version) VALUES ('042_loans')
ON CONFLICT DO NOTHING;
