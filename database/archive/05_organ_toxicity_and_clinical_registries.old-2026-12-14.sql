-- ============================================================================
-- ARPA_Pro Phase 6: Organ Toxicity, Renal eGFR Thresholds, Cumulative QT &
-- Serotonin Registries, Pulmonary Toxicity, and Pregnancy/Reproductive Risks
-- ============================================================================

-- 1. Structured 7-Organ Toxicity Profiles (FDA DILIrank, Pulmonary, Cardiac, etc.)
CREATE TABLE IF NOT EXISTS ingredient_organ_toxicity (
    tox_id                 SERIAL PRIMARY KEY,
    ingredient_id          TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    organ_system           TEXT NOT NULL CHECK (
                               organ_system IN (
                                   'HEPATIC',
                                   'RENAL',
                                   'CARDIAC',
                                   'NEUROLOGICAL',
                                   'HEMATOLOGICAL',
                                   'GASTROINTESTINAL',
                                   'PULMONARY'
                               )
                           ),
    risk_tier              TEXT NOT NULL CHECK (
                               risk_tier IN (
                                   'HIGH',
                                   'MODERATE',
                                   'LOW_OR_RARE',
                                   'CONTRAINDICATED_IN_DISEASE'
                               )
                           ),
    classification_label   TEXT NOT NULL,
    mechanism              TEXT NOT NULL,
    clinical_manifestation TEXT NOT NULL,
    patient_risk_modifier  TEXT,
    monitoring_guidance    TEXT NOT NULL,
    evidence_source        TEXT NOT NULL,
    ref_code               TEXT NOT NULL REFERENCES scientific_references(ref_code),
    created_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ingredient_id, organ_system, classification_label)
);

-- 2. Exact Renal Function (eGFR) Threshold & Dose Adjustment Rules
CREATE TABLE IF NOT EXISTS ingredient_renal_rules (
    renal_rule_id          SERIAL PRIMARY KEY,
    ingredient_id          TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    egfr_threshold         NUMERIC(5, 1) NOT NULL,  -- Triggers when patient eGFR < egfr_threshold
    action_severity        TEXT NOT NULL CHECK (
                               action_severity IN (
                                   'CONTRAINDICATED',
                                   'AVOID',
                                   'DOSE_REDUCE',
                                   'MONITOR'
                               )
                           ),
    clinical_risk          TEXT NOT NULL,
    dosing_recommendation  TEXT NOT NULL,
    ref_code               TEXT NOT NULL REFERENCES scientific_references(ref_code),
    created_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ingredient_id, egfr_threshold)
);

-- 3. Cumulative QT Prolongation & Serotonin Burden Registries
CREATE TABLE IF NOT EXISTS ingredient_syndrome_registries (
    reg_id                 SERIAL PRIMARY KEY,
    ingredient_id          TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    syndrome_type          TEXT NOT NULL CHECK (
                               syndrome_type IN ('QT_PROLONGATION', 'SEROTONIN_BURDEN')
                           ),
    risk_category          TEXT NOT NULL CHECK (
                               risk_category IN (
                                   'KNOWN_TDP',
                                   'POSSIBLE_TDP',
                                   'CONDITIONAL_TDP',
                                   'HIGH_RISK_MAOI_OR_LINEZOLID',
                                   'MODERATE_SEROTONERGIC',
                                   'ADJUNCT_SEROTONERGIC'
                               )
                           ),
    burden_weight          INTEGER NOT NULL DEFAULT 1,
    mechanism              TEXT NOT NULL,
    clinical_guidance      TEXT NOT NULL,
    ref_code               TEXT NOT NULL REFERENCES scientific_references(ref_code),
    created_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ingredient_id, syndrome_type)
);

-- 4. Pregnancy, Teratogenicity & Lactation Risk Profiles (FDA PLLR / TERIS)
CREATE TABLE IF NOT EXISTS ingredient_reproductive_risks (
    repro_id                SERIAL PRIMARY KEY,
    ingredient_id           TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    pregnancy_risk_tier     TEXT NOT NULL CHECK (
                                pregnancy_risk_tier IN (
                                    'CONTRAINDICATED',
                                    'HIGH_TERATOGENIC_RISK',
                                    'TRIMESTER_SPECIFIC_RISK',
                                    'CAUTION_USE_IF_BENEFIT_OUTWEIGHS'
                                )
                            ),
    trimester_notes         TEXT NOT NULL,
    fetal_risk_summary      TEXT NOT NULL,
    lactation_note          TEXT,
    clinical_recommendation TEXT NOT NULL,
    ref_code                TEXT NOT NULL REFERENCES scientific_references(ref_code),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ingredient_id)
);

CREATE INDEX IF NOT EXISTS idx_organ_tox_ing ON ingredient_organ_toxicity (ingredient_id);
CREATE INDEX IF NOT EXISTS idx_organ_tox_sys ON ingredient_organ_toxicity (organ_system, risk_tier);
CREATE INDEX IF NOT EXISTS idx_renal_rules_ing ON ingredient_renal_rules (ingredient_id, egfr_threshold);
CREATE INDEX IF NOT EXISTS idx_syndrome_reg_ing ON ingredient_syndrome_registries (ingredient_id, syndrome_type);
CREATE INDEX IF NOT EXISTS idx_repro_risks_ing ON ingredient_reproductive_risks (ingredient_id);