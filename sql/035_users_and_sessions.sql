-- Users and sign-in Sessions (#327).

CREATE TABLE IF NOT EXISTS users (
  id                   BIGSERIAL PRIMARY KEY,
  username             TEXT NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9._-]{3,32}$'),
  password_hash        TEXT,
  must_change_password BOOLEAN NOT NULL DEFAULT FALSE,
  is_active            BOOLEAN NOT NULL DEFAULT TRUE,
  password_changed_at  TIMESTAMPTZ,
  created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE OR REPLACE FUNCTION users_username_is_permanent()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
  IF NEW.username <> OLD.username THEN
    RAISE EXCEPTION 'User % cannot be renamed', OLD.username;
  END IF;
  RETURN NEW;
END$$;

DROP TRIGGER IF EXISTS users_username_is_permanent ON users;
CREATE TRIGGER users_username_is_permanent
  BEFORE UPDATE OF username ON users
  FOR EACH ROW EXECUTE FUNCTION users_username_is_permanent();

-- The System user: automated backend work acts as it. No password, so it can never sign in.
INSERT INTO users (username, password_hash) VALUES ('system', NULL)
ON CONFLICT (username) DO NOTHING;

-- Never exported in Snapshots.
CREATE TABLE IF NOT EXISTS sessions (
  token_hash   BYTEA PRIMARY KEY,
  user_id      BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at   TIMESTAMPTZ NOT NULL,
  last_seen_at TIMESTAMPTZ NOT NULL,
  ip           TEXT,
  user_agent   TEXT
);

CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id);

INSERT INTO schema_migrations (version) VALUES ('035_users_and_sessions')
ON CONFLICT DO NOTHING;
