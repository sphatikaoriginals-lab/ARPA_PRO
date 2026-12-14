CREATE TABLE IF NOT EXISTS scientific_references (
    ref_code          TEXT PRIMARY KEY,
    title             TEXT NOT NULL,
    organization      TEXT NOT NULL,
    publication_year  INTEGER,
    category          TEXT NOT NULL,
    citation_text     TEXT NOT NULL,
    url               TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS ingredient_pk_mechanisms (
    mech_id             SERIAL PRIMARY KEY,
    ingredient_id       TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    pathway_type        TEXT NOT NULL CHECK (pathway_type IN ('CYP', 'UGT', 'TRANSPORTER')),
    pathway_name        TEXT NOT NULL,
    role                TEXT NOT NULL CHECK (role IN ('substrate', 'inhibitor', 'inducer')),
    potency_or_class    TEXT NOT NULL,
    auc_change_band     TEXT,
    is_regulatory_index BOOLEAN NOT NULL DEFAULT FALSE,
    is_nti              BOOLEAN NOT NULL DEFAULT FALSE,
    clinical_note       TEXT,
    ref_code            TEXT NOT NULL REFERENCES scientific_references(ref_code),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ingredient_id, pathway_name, role)
);

CREATE TABLE IF NOT EXISTS ddi_evidence_rules (
    ddi_id              SERIAL PRIMARY KEY,
    ingredient_a_id     TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    ingredient_b_id     TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    object_role         TEXT,
    pathway_or_class    TEXT NOT NULL,
    severity            TEXT NOT NULL CHECK (severity IN ('Contraindicated', 'Major', 'Moderate', 'Minor')),
    evidence_grade      TEXT NOT NULL CHECK (evidence_grade IN ('High', 'Moderate', 'Low', 'Theoretical')),
    evidence_basis      TEXT NOT NULL,
    actionability       TEXT NOT NULL CHECK (actionability IN ('Avoid', 'Adjust Dose', 'Monitor Closely', 'Separate Timing', 'Informational')),
    expected_effect     TEXT NOT NULL,
    clinical_management TEXT NOT NULL,
    ref_code            TEXT NOT NULL REFERENCES scientific_references(ref_code),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ingredient_a_id, ingredient_b_id, pathway_or_class)
);

CREATE TABLE IF NOT EXISTS nice_review_rules (
    rule_code           TEXT PRIMARY KEY,
    rule_name           TEXT NOT NULL,
    category            TEXT NOT NULL,
    severity            TEXT NOT NULL CHECK (severity IN ('High', 'Moderate', 'Advisory')),
    trigger_type        TEXT NOT NULL,
    trigger_config      JSONB NOT NULL,
    clinical_rationale  TEXT NOT NULL,
    recommended_action  TEXT NOT NULL,
    ref_code            TEXT NOT NULL REFERENCES scientific_references(ref_code),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_pk_mech_ingredient ON ingredient_pk_mechanisms (ingredient_id);
CREATE INDEX IF NOT EXISTS idx_pk_mech_pathway ON ingredient_pk_mechanisms (pathway_name, role);
CREATE INDEX IF NOT EXISTS idx_ddi_rules_pair ON ddi_evidence_rules (ingredient_a_id, ingredient_b_id);
CREATE INDEX IF NOT EXISTS idx_ddi_rules_b ON ddi_evidence_rules (ingredient_b_id);
