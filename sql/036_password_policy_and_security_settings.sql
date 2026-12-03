-- Password policy and Security settings (#334).

-- Single row. Durations: a whole number above 0 then s, m, h, d or y (a year is 365.24219 days);
-- the app enforces the ranges (idle 5m–30d, max lifetime ≥ idle and ≤ 365d).
CREATE TABLE IF NOT EXISTS security_settings (
  id                   SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  password_min_length  INTEGER NOT NULL DEFAULT 12 CHECK (password_min_length BETWEEN 8 AND 128),
  password_history     INTEGER NOT NULL DEFAULT 3 CHECK (password_history BETWEEN 0 AND 24),
  password_attacker    TEXT NOT NULL DEFAULT 'identity-thief'
    CHECK (lower(password_attacker) IN ('script-kiddie', 'identity-thief', 'crime-ring', 'government')),
  password_crack_time  TEXT NOT NULL DEFAULT '3y' CHECK (password_crack_time ~ '^[0-9]*[1-9][0-9]*[smhdy]$'),
  session_idle_timeout TEXT NOT NULL DEFAULT '8h' CHECK (session_idle_timeout ~ '^[0-9]*[1-9][0-9]*[smhdy]$'),
  session_max_lifetime TEXT NOT NULL DEFAULT '7d' CHECK (session_max_lifetime ~ '^[0-9]*[1-9][0-9]*[smhdy]$'),
  updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO security_settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

-- The last password_history hashes per User, counting the current password.
CREATE TABLE IF NOT EXISTS user_password_history (
  id            BIGSERIAL PRIMARY KEY,
  user_id       BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  password_hash TEXT NOT NULL,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_user_password_history_user_created
  ON user_password_history(user_id, created_at DESC, id DESC);

-- Existing Users' current passwords start their history.
INSERT INTO user_password_history (user_id, password_hash, created_at)
SELECT u.id, u.password_hash, COALESCE(u.password_changed_at, u.created_at)
FROM users u
WHERE u.password_hash IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM user_password_history h WHERE h.user_id = u.id);

INSERT INTO schema_migrations (version) VALUES ('036_password_policy_and_security_settings')
ON CONFLICT DO NOTHING;
