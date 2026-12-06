-- Loan odd-days interest method (#378). An interest period that is exactly one scheduled period
-- is charged at the equivalent periodic rate; any other (odd-days) interval is charged by the
-- Loan's method on the effective annual rate e:
--   simple:   balance x e x days / 365
--   compound: balance x ((1 + e)^(days / 365) - 1)
-- Lenders differ; simple is the default.

ALTER TABLE loans ADD COLUMN IF NOT EXISTS odd_days_method TEXT NOT NULL DEFAULT 'simple';

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'chk_loans_odd_days_method'
  ) THEN
    ALTER TABLE loans ADD CONSTRAINT chk_loans_odd_days_method
      CHECK (odd_days_method IN ('simple', 'compound'));
  END IF;
END
$$;

INSERT INTO schema_migrations (version) VALUES ('045_loan_odd_days_method')
ON CONFLICT DO NOTHING;
