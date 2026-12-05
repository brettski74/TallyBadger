-- Audit attribution (#335, ADR-0003): who created and last updated each audited record,
-- and through which API key. *_by holds the username as text (no FK); *_via holds the
-- API key name, or NULL for a Session. The app names the actor per connection with
-- set_config('tallybadger.audit_user' / 'tallybadger.audit_via'); a connection that names
-- none (backend processes, migrations) is the System user. Existing rows read as system.

CREATE OR REPLACE FUNCTION tallybadger_stamp_audit_fields()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
  actor TEXT := COALESCE(NULLIF(current_setting('tallybadger.audit_user', TRUE), ''), 'system');
  via   TEXT := NULLIF(current_setting('tallybadger.audit_via', TRUE), '');
  audit TEXT[] := ARRAY['created_by', 'created_via', 'updated_by', 'updated_via', 'updated_at'];
BEGIN
  IF TG_OP = 'INSERT' THEN
    -- A Snapshot import supplies the archive's values; keep them.
    IF NEW.created_by IS NULL THEN
      NEW.created_by := actor;
      NEW.created_via := via;
    END IF;
    NEW.created_at := COALESCE(NEW.created_at, NOW());
    IF NEW.updated_by IS NULL THEN
      NEW.updated_by := NEW.created_by;
      NEW.updated_via := NEW.created_via;
    END IF;
    NEW.updated_at := COALESCE(NEW.updated_at, NEW.created_at);
    RETURN NEW;
  END IF;

  NEW.created_by := OLD.created_by;
  NEW.created_via := OLD.created_via;
  -- Trigger arguments name bookkeeping columns (e.g. api_keys.last_used_at) whose
  -- changes alone are not an update by anyone.
  IF TG_NARGS > 0
     AND (to_jsonb(NEW) - audit - TG_ARGV::TEXT[]) = (to_jsonb(OLD) - audit - TG_ARGV::TEXT[]) THEN
    NEW.updated_by := OLD.updated_by;
    NEW.updated_via := OLD.updated_via;
    NEW.updated_at := OLD.updated_at;
    RETURN NEW;
  END IF;
  NEW.updated_by := actor;
  NEW.updated_via := via;
  IF NEW.updated_at IS NOT DISTINCT FROM OLD.updated_at THEN
    NEW.updated_at := NOW();
  END IF;
  RETURN NEW;
END$$;

DO $$
DECLARE
  audited CONSTANT TEXT[][] := ARRAY[
    ['journal_entries', ''],
    ['attachments', ''],
    ['journal_entry_attachments', ''],
    ['cheques', ''],
    ['accrual_plans', ''],
    ['accrual_obligations', ''],
    ['settlement_allocations', ''],
    ['import_batches', ''],
    ['accounts', ''],
    ['parties', ''],
    ['party_match_patterns', ''],
    ['import_templates', ''],
    ['cel_rule_sets', ''],
    ['ledger_settings', ''],
    ['journal_entry_filter_presets', ''],
    ['cheque_register_filter_presets', ''],
    ['users', 'password_hash'],
    ['roles', ''],
    ['api_keys', 'last_used_at'],
    ['security_settings', '']
  ];
  t TEXT;
  ignored TEXT;
  i INT;
BEGIN
  FOR i IN 1 .. array_length(audited, 1) LOOP
    t := audited[i][1];
    ignored := audited[i][2];
    EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS created_by TEXT NOT NULL DEFAULT %L', t, 'system');
    EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS updated_by TEXT NOT NULL DEFAULT %L', t, 'system');
    EXECUTE format('ALTER TABLE %I ALTER COLUMN created_by DROP DEFAULT, ALTER COLUMN updated_by DROP DEFAULT', t);
    EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS created_via TEXT', t);
    EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS updated_via TEXT', t);
    -- Tables without a timestamp gain nullable ones: NULL for existing rows.
    EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ', t);
    EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ', t);
    EXECUTE format('DROP TRIGGER IF EXISTS %I ON %I', t || '_audit_fields', t);
    EXECUTE format(
      'CREATE TRIGGER %I BEFORE INSERT OR UPDATE ON %I FOR EACH ROW EXECUTE FUNCTION tallybadger_stamp_audit_fields(%s)',
      t || '_audit_fields', t, CASE WHEN ignored = '' THEN '' ELSE quote_literal(ignored) END
    );
  END LOOP;
END$$;

INSERT INTO schema_migrations (version) VALUES ('039_audit_attribution')
ON CONFLICT DO NOTHING;
