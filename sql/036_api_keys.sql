-- API keys (#328): programmatic Bearer credentials. Only the SHA-256 of the secret is
-- stored; key_id (from the secret tb_<key id>_<random>) names the row to look up.
-- The System API key (is_system) is reconciled at startup from TALLYBADGER_SERVICE_API_KEY
-- in the Instance .env and is never in a Snapshot (ADR-0005).
CREATE TABLE IF NOT EXISTS api_keys (
  id           BIGSERIAL PRIMARY KEY,
  key_id       TEXT NOT NULL UNIQUE CHECK (key_id ~ '^[0-9a-f]{16}$'),
  user_id      BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name         TEXT NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 100),
  secret_hash  BYTEA NOT NULL,
  permissions  TEXT[] NOT NULL DEFAULT '{}',
  expires_at   TIMESTAMPTZ,
  last_used_at TIMESTAMPTZ,
  revoked_at   TIMESTAMPTZ,
  is_system    BOOLEAN NOT NULL DEFAULT FALSE,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS api_keys_live_name_per_user
  ON api_keys (user_id, name) WHERE revoked_at IS NULL;
