-- ===========================================================================
-- Per-ingredient pharmacokinetic profiles, the quotes behind them, and the
-- kinetic constants that ChEMBL does not hold (induction, time-dependent
-- inhibition, Ki values taken from papers).
--
-- From ARPA_Pro_PK_pathways_Dec2026.xlsx and the 28 Dec tabs of
-- ARPA_Pro_enzyme_protein_constants_Dec2026.xlsx.
--
-- Values are kept as the source printed them ("approximately 50% to 60%",
-- "2.75 (+/-0.81) h"), because a PK figure without its conditions is not a
-- fact. Nothing here is clinician reviewed.
-- ===========================================================================

CREATE TABLE IF NOT EXISTS ingredient_pk_profile (
    ingredient_id        TEXT PRIMARY KEY REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    molecule_class       TEXT,
    oral_bioavailability TEXT,
    tmax                 TEXT,
    food_effect          TEXT,
    protein_binding      TEXT,
    volume_distribution  TEXT,
    metabolising_enzymes TEXT,
    enzyme_inhibition    TEXT,
    enzyme_induction     TEXT,
    active_metabolites   TEXT,
    prodrug_activation   TEXT,
    transporter_substrate TEXT,
    transporter_inhibitor TEXT,
    fe_unchanged         TEXT,
    elimination_route    TEXT,
    half_life            TEXT,
    clearance            TEXT,
    fm_metabolised       TEXT,
    fm_basis             TEXT,
    sources_used         TEXT,
    fields_filled        INTEGER,
    note                 TEXT,
    is_biologic          BOOLEAN NOT NULL DEFAULT FALSE,
    source               TEXT NOT NULL,
    reviewed_by          TEXT,
    reviewed_on          DATE,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- The sentence each PK value rests on. A number a doctor cannot trace is a
-- number a doctor should not act on.
CREATE TABLE IF NOT EXISTS ingredient_pk_provenance (
    provenance_id    SERIAL PRIMARY KEY,
    ingredient_id    TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    field            TEXT NOT NULL,
    value_recorded   TEXT,
    source_quote     TEXT NOT NULL,
    source_title     TEXT,
    source_kind      TEXT,
    source_date      TEXT,
    date_read        TEXT,
    source_url       TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Where two labels disagree, both readings are kept. Picking one silently
-- would hide the disagreement from the only person who can judge it.
CREATE TABLE IF NOT EXISTS ingredient_pk_conflicts (
    conflict_id      SERIAL PRIMARY KEY,
    ingredient_id    TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    field            TEXT NOT NULL,
    values_disagree  TEXT NOT NULL,
    source_ids       TEXT,
    sources          TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Induction (Indmax/Emax, EC50), time-dependent inhibition (KI, kinact) and
-- Ki values read from papers. One table, because all three answer the same
-- question: how hard does this drug push on that enzyme, with what number.
CREATE TABLE IF NOT EXISTS ingredient_kinetic_constants (
    kinetic_id       SERIAL PRIMARY KEY,
    ingredient_id    TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    target_label     TEXT NOT NULL,
    kind             TEXT NOT NULL CHECK (kind IN ('induction', 'time_dependent_inhibition', 'literature_inhibition')),
    parameter        TEXT NOT NULL,
    value_as_printed TEXT,
    value_numeric    NUMERIC(20, 6),
    units            TEXT,
    second_parameter TEXT,              -- EC50 for induction, kinact for TDI
    second_value     TEXT,
    second_units     TEXT,
    test_system      TEXT,
    derivation       TEXT,              -- "calculated by the paper as IC50 / 2", where said
    source           TEXT NOT NULL,
    doi              TEXT,
    pmid             TEXT,
    source_url       TEXT,
    date_read        TEXT,
    note             TEXT,
    reviewed_by      TEXT,
    reviewed_on      DATE,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_pk_provenance_ing ON ingredient_pk_provenance (ingredient_id, field);
CREATE INDEX IF NOT EXISTS idx_pk_conflicts_ing ON ingredient_pk_conflicts (ingredient_id);
CREATE INDEX IF NOT EXISTS idx_kinetic_ing ON ingredient_kinetic_constants (ingredient_id, target_label);
