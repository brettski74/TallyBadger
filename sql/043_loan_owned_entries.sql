-- Loan-owned journal entries (#381, ADR-0007): entries a Loan posts carry the Loan and a kind.
-- Journal edit and delete refuse them; the Loan recomputes or removes them itself. Payments and
-- other activity on a Loan's account are ordinary entries and stay unmarked.

ALTER TABLE journal_entries
  ADD COLUMN IF NOT EXISTS loan_id BIGINT REFERENCES loans(id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE journal_entries ADD COLUMN IF NOT EXISTS loan_entry_kind TEXT;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_journal_entries_loan_entry_kind') THEN
    ALTER TABLE journal_entries ADD CONSTRAINT chk_journal_entries_loan_entry_kind CHECK (
      (loan_id IS NULL) = (loan_entry_kind IS NULL)
      AND (loan_entry_kind IS NULL OR loan_entry_kind IN (
        'interest_charge', 'reconciliation_adjustment', 'balance_transfer', 'prepayment_penalty'))
    );
  END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_journal_entries_loan
  ON journal_entries (loan_id, loan_entry_kind, entry_date) WHERE loan_id IS NOT NULL;

-- Opening reconciliation adjustments posted before the marking existed (#380).
UPDATE journal_entries je
SET loan_id = r.loan_id, loan_entry_kind = 'reconciliation_adjustment'
FROM loan_reconciliations r
WHERE r.adjustment_entry_id = je.id AND je.loan_id IS NULL;

INSERT INTO schema_migrations (version) VALUES ('043_loan_owned_entries')
ON CONFLICT DO NOTHING;
