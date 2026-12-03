-- Roles and Permissions (#331): each User has one Role, a named set of Permissions.
-- The Permission catalogue lives in code (tallybadger.auth.permissions); built-in Roles
-- are seeded here and can't be edited or deleted. The System Role belongs to the System
-- user only.

CREATE TABLE IF NOT EXISTS roles (
  id         BIGSERIAL PRIMARY KEY,
  name       TEXT NOT NULL UNIQUE CHECK (length(btrim(name)) BETWEEN 1 AND 64),
  is_builtin BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS role_permissions (
  role_id    BIGINT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
  permission TEXT NOT NULL,
  PRIMARY KEY (role_id, permission)
);

INSERT INTO roles (name, is_builtin) VALUES
  ('Administrator', TRUE), ('Bookkeeper', TRUE), ('Viewer', TRUE), ('System', TRUE)
ON CONFLICT (name) DO NOTHING;

INSERT INTO role_permissions (role_id, permission)
SELECT r.id, seed.permission
FROM (VALUES
  ('Administrator', 'accounts:read'),
  ('Administrator', 'accounts:create'),
  ('Administrator', 'accounts:update'),
  ('Administrator', 'parties:read'),
  ('Administrator', 'parties:create'),
  ('Administrator', 'parties:update'),
  ('Administrator', 'journal-entries:read'),
  ('Administrator', 'journal-entries:create'),
  ('Administrator', 'journal-entries:update'),
  ('Administrator', 'journal-entries:delete'),
  ('Administrator', 'attachments:read'),
  ('Administrator', 'attachments:create'),
  ('Administrator', 'attachments:delete'),
  ('Administrator', 'accrual-plans:read'),
  ('Administrator', 'accrual-plans:create'),
  ('Administrator', 'accrual-plans:update'),
  ('Administrator', 'accrual-plans:delete'),
  ('Administrator', 'obligations:read'),
  ('Administrator', 'obligations:update'),
  ('Administrator', 'settlements:create'),
  ('Administrator', 'cheques:read'),
  ('Administrator', 'cheques:create'),
  ('Administrator', 'cheques:update'),
  ('Administrator', 'imports:execute'),
  ('Administrator', 'import-batches:read'),
  ('Administrator', 'import-batches:delete'),
  ('Administrator', 'import-templates:read'),
  ('Administrator', 'import-templates:create'),
  ('Administrator', 'import-templates:update'),
  ('Administrator', 'import-templates:delete'),
  ('Administrator', 'cel-rule-sets:read'),
  ('Administrator', 'cel-rule-sets:create'),
  ('Administrator', 'cel-rule-sets:update'),
  ('Administrator', 'cel-rule-sets:delete'),
  ('Administrator', 'filter-presets:read'),
  ('Administrator', 'filter-presets:create'),
  ('Administrator', 'filter-presets:update'),
  ('Administrator', 'filter-presets:delete'),
  ('Administrator', 'ledger-settings:read'),
  ('Administrator', 'ledger-settings:update'),
  ('Administrator', 'reports:read'),
  ('Administrator', 'scanner:use'),
  ('Administrator', 'backup:export'),
  ('Administrator', 'backup:import'),
  ('Administrator', 'users:manage'),
  ('Administrator', 'roles:manage'),
  ('Administrator', 'api-keys:create'),
  ('Administrator', 'security-settings:read'),
  ('Administrator', 'security-settings:update'),
  ('Bookkeeper', 'accounts:read'),
  ('Bookkeeper', 'accounts:create'),
  ('Bookkeeper', 'accounts:update'),
  ('Bookkeeper', 'parties:read'),
  ('Bookkeeper', 'parties:create'),
  ('Bookkeeper', 'parties:update'),
  ('Bookkeeper', 'journal-entries:read'),
  ('Bookkeeper', 'journal-entries:create'),
  ('Bookkeeper', 'journal-entries:update'),
  ('Bookkeeper', 'journal-entries:delete'),
  ('Bookkeeper', 'attachments:read'),
  ('Bookkeeper', 'attachments:create'),
  ('Bookkeeper', 'attachments:delete'),
  ('Bookkeeper', 'accrual-plans:read'),
  ('Bookkeeper', 'accrual-plans:create'),
  ('Bookkeeper', 'accrual-plans:update'),
  ('Bookkeeper', 'accrual-plans:delete'),
  ('Bookkeeper', 'obligations:read'),
  ('Bookkeeper', 'obligations:update'),
  ('Bookkeeper', 'settlements:create'),
  ('Bookkeeper', 'cheques:read'),
  ('Bookkeeper', 'cheques:create'),
  ('Bookkeeper', 'cheques:update'),
  ('Bookkeeper', 'imports:execute'),
  ('Bookkeeper', 'import-batches:read'),
  ('Bookkeeper', 'import-batches:delete'),
  ('Bookkeeper', 'import-templates:read'),
  ('Bookkeeper', 'import-templates:create'),
  ('Bookkeeper', 'import-templates:update'),
  ('Bookkeeper', 'import-templates:delete'),
  ('Bookkeeper', 'cel-rule-sets:read'),
  ('Bookkeeper', 'cel-rule-sets:create'),
  ('Bookkeeper', 'cel-rule-sets:update'),
  ('Bookkeeper', 'cel-rule-sets:delete'),
  ('Bookkeeper', 'filter-presets:read'),
  ('Bookkeeper', 'filter-presets:create'),
  ('Bookkeeper', 'filter-presets:update'),
  ('Bookkeeper', 'filter-presets:delete'),
  ('Bookkeeper', 'ledger-settings:read'),
  ('Bookkeeper', 'ledger-settings:update'),
  ('Bookkeeper', 'reports:read'),
  ('Bookkeeper', 'scanner:use'),
  ('Bookkeeper', 'backup:export'),
  ('Bookkeeper', 'api-keys:create'),
  ('Bookkeeper', 'security-settings:read'),
  ('Viewer', 'accounts:read'),
  ('Viewer', 'parties:read'),
  ('Viewer', 'journal-entries:read'),
  ('Viewer', 'attachments:read'),
  ('Viewer', 'accrual-plans:read'),
  ('Viewer', 'obligations:read'),
  ('Viewer', 'cheques:read'),
  ('Viewer', 'import-batches:read'),
  ('Viewer', 'import-templates:read'),
  ('Viewer', 'cel-rule-sets:read'),
  ('Viewer', 'filter-presets:read'),
  ('Viewer', 'ledger-settings:read'),
  ('Viewer', 'reports:read'),
  ('Viewer', 'security-settings:read'),
  ('System', 'backup:export')
) AS seed(role_name, permission)
JOIN roles r ON r.name = seed.role_name
ON CONFLICT DO NOTHING;

ALTER TABLE users ADD COLUMN IF NOT EXISTS role_id BIGINT REFERENCES roles(id);
UPDATE users SET role_id = (SELECT id FROM roles WHERE name = 'System')
WHERE username = 'system' AND role_id IS NULL;
UPDATE users SET role_id = (SELECT id FROM roles WHERE name = 'Administrator')
WHERE role_id IS NULL;
ALTER TABLE users ALTER COLUMN role_id SET NOT NULL;

-- The System user always has the System Role, and nobody else may. Forcing it here also
-- lets 035's System user insert run again (migrations are re-applied) without a role_id.
CREATE OR REPLACE FUNCTION users_system_role_rule()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
  system_role BIGINT := (SELECT id FROM roles WHERE name = 'System');
BEGIN
  IF NEW.username = 'system' THEN
    NEW.role_id := system_role;
  ELSIF NEW.role_id = system_role THEN
    RAISE EXCEPTION 'The System Role can''t be assigned to %', NEW.username;
  END IF;
  RETURN NEW;
END$$;

DROP TRIGGER IF EXISTS users_system_role_rule ON users;
CREATE TRIGGER users_system_role_rule
  BEFORE INSERT OR UPDATE OF role_id ON users
  FOR EACH ROW EXECUTE FUNCTION users_system_role_rule();

INSERT INTO schema_migrations (version) VALUES ('037_roles_and_permissions')
ON CONFLICT DO NOTHING;
