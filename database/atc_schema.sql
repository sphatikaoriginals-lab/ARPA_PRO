CREATE EXTENSION IF NOT EXISTS citext;

-- 5-level WHO ATC hierarchy (Level 1 to Level 5)
CREATE TABLE IF NOT EXISTS who_atc_codes (
    atc_code TEXT PRIMARY KEY,
    atc_name CITEXT NOT NULL,
    atc_level SMALLINT NOT NULL CHECK (atc_level BETWEEN 1 AND 5),
    parent_code TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Route-wise Defined Daily Doses (one Level 5 code can have multiple routes)
CREATE TABLE IF NOT EXISTS who_atc_ddd (
    ddd_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    atc_code TEXT NOT NULL REFERENCES who_atc_codes(atc_code) ON DELETE CASCADE,
    ddd_value NUMERIC(12, 4) NOT NULL CHECK (ddd_value > 0),
    ddd_unit TEXT NOT NULL,
    adm_route TEXT NOT NULL,
    note TEXT,
    UNIQUE NULLS NOT DISTINCT (atc_code, ddd_value, ddd_unit, adm_route, note)
);

CREATE INDEX IF NOT EXISTS idx_who_atc_name ON who_atc_codes(atc_name);
CREATE INDEX IF NOT EXISTS idx_who_atc_level ON who_atc_codes(atc_level);
CREATE INDEX IF NOT EXISTS idx_who_atc_parent ON who_atc_codes(parent_code);
CREATE INDEX IF NOT EXISTS idx_who_atc_ddd_code ON who_atc_ddd(atc_code);