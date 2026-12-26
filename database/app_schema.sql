-- Application database. Applied at every start; every statement is idempotent.
CREATE TABLE IF NOT EXISTS organizations (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  ask_enabled BOOLEAN NOT NULL DEFAULT TRUE,       -- natural-language questions allowed
  superset_database_id INT,
  superset_role_id INT,
  content_version TEXT,                            -- version of the ready-made dashboards installed
  provisioned_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS app_users (
  id SERIAL PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  full_name TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL CHECK (role IN ('admin', 'user')),
  organization_id TEXT REFERENCES organizations(id),  -- empty for administrators of the whole portal
  can_ask BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS login_attempts (
  key TEXT PRIMARY KEY, failures INT NOT NULL DEFAULT 0, locked_until TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS used_tokens (jti TEXT PRIMARY KEY, expires_at TIMESTAMPTZ NOT NULL);
CREATE TABLE IF NOT EXISTS dashboards (
  id SERIAL PRIMARY KEY,
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  kind TEXT NOT NULL CHECK (kind IN ('ready', 'saved', 'answer')),
  user_key TEXT,                                   -- owner of saved and answer dashboards
  template_key TEXT,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  superset_id INT NOT NULL,
  embedded_uuid TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS dashboards_ready ON dashboards (organization_id, template_key) WHERE kind = 'ready';
CREATE UNIQUE INDEX IF NOT EXISTS dashboards_saved ON dashboards (organization_id, user_key) WHERE kind = 'saved';
CREATE TABLE IF NOT EXISTS questions (
  id BIGSERIAL PRIMARY KEY,
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  user_key TEXT NOT NULL,
  question TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',           -- queued, running, done, failed
  step TEXT NOT NULL DEFAULT 'queued',             -- generate, validate, execute, explain, publish
  sql TEXT,
  attempts JSONB NOT NULL DEFAULT '[]',
  columns JSONB, rows JSONB, row_count INT, truncated BOOLEAN,
  chart JSONB, summary TEXT, indicators JSONB,
  dashboard_id INT REFERENCES dashboards(id) ON DELETE SET NULL,
  dataset_id INT, chart_id INT, saved BOOLEAN NOT NULL DEFAULT FALSE,
  error TEXT, timings JSONB NOT NULL DEFAULT '{}',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS questions_user ON questions (organization_id, user_key, id DESC);
CREATE TABLE IF NOT EXISTS audit_events (
  id BIGSERIAL PRIMARY KEY, event TEXT NOT NULL, organization_id TEXT, user_key TEXT,
  details JSONB NOT NULL DEFAULT '{}', created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE app_users ALTER COLUMN organization_id DROP NOT NULL;
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value JSONB NOT NULL);
