-- Logins, sessions and the clinical audit trail.
--
-- The audit log is not only operations hygiene: it is the clinical record of
-- what ARPA showed a prescriber and when, the basis for investigating a
-- reported wrong alert, and the only way to answer "who was affected" after a
-- data incident.

CREATE TABLE IF NOT EXISTS app_clinics (
    clinic_id    TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS app_users (
    user_id        TEXT PRIMARY KEY,
    clinic_id      TEXT REFERENCES app_clinics(clinic_id) ON DELETE SET NULL,
    email          TEXT NOT NULL UNIQUE,
    full_name      TEXT NOT NULL,
    password_hash  TEXT NOT NULL,
    role           TEXT NOT NULL DEFAULT 'prescriber'
                   CHECK (role IN ('prescriber', 'admin')),
    is_active      BOOLEAN NOT NULL DEFAULT TRUE,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_login_at  TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_app_users_email ON app_users (LOWER(email));

CREATE TABLE IF NOT EXISTS app_sessions (
    session_id   TEXT PRIMARY KEY,          -- sha256 of the cookie value
    user_id      TEXT NOT NULL REFERENCES app_users(user_id) ON DELETE CASCADE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at   TIMESTAMPTZ NOT NULL,
    user_agent   TEXT,
    revoked_at   TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_app_sessions_user ON app_sessions (user_id);
CREATE INDEX IF NOT EXISTS idx_app_sessions_expiry ON app_sessions (expires_at);

-- One row per prescription audit. request_payload and response_payload are
-- the exact JSON in and out, so a result can be reconstructed exactly.
CREATE TABLE IF NOT EXISTS audit_log (
    audit_id         BIGSERIAL PRIMARY KEY,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    user_id          TEXT REFERENCES app_users(user_id) ON DELETE SET NULL,
    clinic_id        TEXT,
    ruleset_version  TEXT NOT NULL,
    medicines_in     TEXT[] NOT NULL,
    confirmed_items  JSONB,
    patient_context  JSONB,
    overall_risk     TEXT,
    resolved_count   INTEGER,
    unresolved_count INTEGER,
    alert_counts     JSONB,
    checks_skipped   JSONB,
    duration_ms      INTEGER,
    response_payload JSONB
);

CREATE INDEX IF NOT EXISTS idx_audit_log_created ON audit_log (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_log_user ON audit_log (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_log_risk ON audit_log (overall_risk);

-- A named, dated release of the clinical rule data. The importer inserts a
-- row; every audit response reports the current version, so you can always
-- answer "which rules produced this result".
CREATE TABLE IF NOT EXISTS ruleset_releases (
    ruleset_version TEXT PRIMARY KEY,
    released_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    notes           TEXT,
    rule_counts     JSONB
);
