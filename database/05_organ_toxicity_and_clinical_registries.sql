-- ============================================================================
-- ARPA_Pro Phase 6: Organ Toxicity, Renal eGFR Thresholds, Cumulative QT &
-- Serotonin Registry, and Pregnancy / Lactation Risks
--
-- Rewritten 2026-12-14 to match exactly what app.py reads and what
-- importers/seed_phase6_clinical_registries.py writes. The previous version
-- (table names ingredient_renal_rules / ingredient_syndrome_registries /
-- ingredient_reproductive_risks) is kept in database/archive/ for reference.
--
-- Safe to run more than once. Run AFTER 03_ddi_evidence_and_mechanisms.sql
-- (needs scientific_references) and schema.sql (needs ingredients).
-- ============================================================================

BEGIN;

-- 0. An older ingredient_organ_toxicity may exist with a different layout.
--    If it is EMPTY: drop it and recreate below.
--    If it has rows: add only the missing timestamp columns and the unique key the
--    seeder needs; stop with a clear message if a data column is missing.
DO $$
DECLARE
    expected  text[] := ARRAY['ingredient_id','organ_system','risk_tier','subtype','mechanism',
                              'patient_modifiers','monitoring_guidance','evidence_source','ref_code',
                              'created_at','updated_at'];
    missing   text[];
    n_rows    bigint;
BEGIN
    IF to_regclass('public.ingredient_organ_toxicity') IS NULL THEN
        RETURN;
    END IF;

    SELECT COALESCE(array_agg(e), '{}') INTO missing
    FROM unnest(expected) AS e
    WHERE NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'ingredient_organ_toxicity' AND column_name = e
    );

    IF cardinality(missing) = 0 THEN
        RETURN;
    END IF;

    EXECUTE 'SELECT COUNT(*) FROM ingredient_organ_toxicity' INTO n_rows;
    IF n_rows = 0 THEN
        RAISE NOTICE 'ingredient_organ_toxicity is empty and missing %; recreating it.', missing;
        DROP TABLE ingredient_organ_toxicity;
        RETURN;
    END IF;

    IF missing <@ ARRAY['created_at','updated_at'] THEN
        RAISE NOTICE 'ingredient_organ_toxicity has % rows; adding %.', n_rows, missing;
        ALTER TABLE ingredient_organ_toxicity ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
        ALTER TABLE ingredient_organ_toxicity ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
    ELSE
        RAISE EXCEPTION 'ingredient_organ_toxicity has % rows but is missing columns %. A backup was taken; inspect with \d ingredient_organ_toxicity.', n_rows, missing;
    END IF;
END $$;

-- 1. Organ toxicity profiles (FDA DILIrank, PneumoTox, CredibleMeds, KDIGO, FDA PLLR)
CREATE TABLE IF NOT EXISTS ingredient_organ_toxicity (
    tox_id              SERIAL PRIMARY KEY,
    ingredient_id       TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    organ_system        TEXT NOT NULL CHECK (organ_system IN (
                            'HEPATOTOXICITY', 'NEPHROTOXICITY', 'CARDIOTOXICITY', 'NEUROTOXICITY',
                            'HEMATOLOGICAL', 'GASTROINTESTINAL', 'PULMONARY', 'REPRODUCTIVE')),
    risk_tier           TEXT NOT NULL CHECK (risk_tier IN (
                            'HIGH_ESTABLISHED', 'MODERATE_ESTABLISHED',
                            'CONDITIONAL_OR_DOSE_DEPENDENT', 'LOW_OR_RARE')),
    subtype             TEXT NOT NULL,
    mechanism           TEXT NOT NULL,
    patient_modifiers   TEXT,
    monitoring_guidance TEXT NOT NULL,
    evidence_source     TEXT NOT NULL,
    ref_code            TEXT NOT NULL REFERENCES scientific_references(ref_code),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ingredient_id, organ_system, subtype)
);

-- 2. Renal eGFR thresholds. A rule fires when patient eGFR <= egfr_max_ml_min.
CREATE TABLE IF NOT EXISTS ingredient_renal_thresholds (
    renal_id            SERIAL PRIMARY KEY,
    ingredient_id       TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    egfr_max_ml_min     NUMERIC(5, 1) NOT NULL CHECK (egfr_max_ml_min > 0),
    severity            TEXT NOT NULL CHECK (severity IN ('Contraindicated', 'Major', 'Moderate', 'Minor')),
    action_type         TEXT NOT NULL CHECK (action_type IN (
                            'AVOID_CONTRAINDICATED', 'REDUCE_DOSE', 'EXTEND_INTERVAL', 'MONITOR_CLOSELY')),
    clinical_rationale  TEXT NOT NULL,
    dosing_guidance     TEXT NOT NULL,
    ref_code            TEXT NOT NULL REFERENCES scientific_references(ref_code),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ingredient_id, egfr_max_ml_min)
);

-- 3. Cumulative QT prolongation and serotonin burden (CredibleMeds, Boyer & Shannon 2005)
CREATE TABLE IF NOT EXISTS ingredient_qt_serotonin_registry (
    reg_id              SERIAL PRIMARY KEY,
    ingredient_id       TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    syndrome_type       TEXT NOT NULL CHECK (syndrome_type IN ('QT_PROLONGATION', 'SEROTONIN_BURDEN')),
    risk_category       TEXT NOT NULL CHECK (risk_category IN ('KNOWN_HIGH', 'POSSIBLE_MODERATE', 'CONDITIONAL')),
    burden_weight       INTEGER NOT NULL DEFAULT 1 CHECK (burden_weight BETWEEN 1 AND 5),
    mechanism           TEXT NOT NULL,
    clinical_guidance   TEXT NOT NULL,
    ref_code            TEXT NOT NULL REFERENCES scientific_references(ref_code),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ingredient_id, syndrome_type)
);

-- 4. Pregnancy and lactation risks (FDA PLLR)
CREATE TABLE IF NOT EXISTS ingredient_pregnancy_risks (
    preg_id             SERIAL PRIMARY KEY,
    ingredient_id       TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    risk_level          TEXT NOT NULL CHECK (risk_level IN (
                            'CONTRAINDICATED_TERATOGEN', 'AVOID_TRIMESTER_SPECIFIC', 'CAUTION_RISK_BENEFIT')),
    trimester_scope     TEXT NOT NULL,
    fetal_risk_summary  TEXT NOT NULL,
    lactation_note      TEXT,
    clinical_management TEXT NOT NULL,
    ref_code            TEXT NOT NULL REFERENCES scientific_references(ref_code),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ingredient_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_organ_tox_ing_sys_subtype
    ON ingredient_organ_toxicity (ingredient_id, organ_system, subtype);
CREATE INDEX IF NOT EXISTS idx_organ_tox_ing    ON ingredient_organ_toxicity (ingredient_id);
CREATE INDEX IF NOT EXISTS idx_organ_tox_sys    ON ingredient_organ_toxicity (organ_system, risk_tier);
CREATE INDEX IF NOT EXISTS idx_renal_thr_ing    ON ingredient_renal_thresholds (ingredient_id, egfr_max_ml_min);
CREATE INDEX IF NOT EXISTS idx_qt_sero_ing      ON ingredient_qt_serotonin_registry (ingredient_id, syndrome_type);
CREATE INDEX IF NOT EXISTS idx_preg_risk_ing    ON ingredient_pregnancy_risks (ingredient_id);

COMMIT;
