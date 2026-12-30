-- ===========================================================================
-- Quantitative PK reference data and measured enzyme/protein constants.
--
-- Everything here is REFERENCE DATA, not a clinical rule: numbers measured or
-- modelled in published work, each row carrying the source it was read from
-- and the date it was read. No row here fires an alert on its own.
--
-- Loaded by importers/import_duet_reference_data.py from the three workbooks
-- in "ARPA Unified Datasource". None of it has been reviewed by a clinician,
-- which is why every table keeps reviewed_by / reviewed_on.
-- ===========================================================================

-- Narrow-therapeutic-index drugs, as regulators list them. ARPA already marks
-- NTI on the PK mechanism rows; this table says WHO says so and how many
-- agencies agree, which that boolean cannot carry.
CREATE TABLE IF NOT EXISTS ingredient_nti_status (
    ingredient_id      TEXT PRIMARY KEY REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    therapeutic_class  TEXT,
    agencies_listing   INTEGER NOT NULL,
    agency_detail      TEXT NOT NULL,          -- "FDA: NTID; EMA: ...", verbatim classifications
    source             TEXT NOT NULL,
    source_date        TEXT,
    reviewed_by        TEXT,
    reviewed_on        DATE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- A prodrug is only as good as the enzyme that activates it: an inhibitor of
-- that enzyme REDUCES effect instead of raising it (codeine + a CYP2D6
-- inhibitor), which is the opposite of the usual reading.
CREATE TABLE IF NOT EXISTS ingredient_prodrug_activation (
    ingredient_id      TEXT PRIMARY KEY REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    active_metabolite  TEXT NOT NULL,
    activating_enzyme  TEXT NOT NULL,
    clinically_used    BOOLEAN,
    evidence_type      TEXT,
    source             TEXT NOT NULL,
    reviewed_by        TEXT,
    reviewed_on        DATE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- fe: the share of a dose leaving unchanged in urine. 1 - fe caps how much of
-- the dose any metabolic interaction can touch.
CREATE TABLE IF NOT EXISTS ingredient_excretion_fraction (
    ingredient_id      TEXT PRIMARY KEY REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    bddcs_class        TEXT,
    fe_percent         NUMERIC(6, 2),
    fe_fraction        NUMERIC(6, 4),
    max_metabolised    NUMERIC(6, 4),          -- 1 - fe, the upper bound on fm
    evidence_type      TEXT,
    source             TEXT NOT NULL,
    source_date        TEXT,
    primary_refs       TEXT,
    reviewed_by        TEXT,
    reviewed_on        DATE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- fm: the share of clearance that runs through one enzyme, per route.
CREATE TABLE IF NOT EXISTS ingredient_metabolic_fraction (
    fraction_id        SERIAL PRIMARY KEY,
    ingredient_id      TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    enzyme             TEXT NOT NULL,
    route              TEXT NOT NULL,
    fm                 NUMERIC(6, 4) NOT NULL,
    evidence_type      TEXT,
    source             TEXT NOT NULL,
    source_date        TEXT,
    note               TEXT,
    reviewed_by        TEXT,
    reviewed_on        DATE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ingredient_id, enzyme, route)
);

-- Fg: how much of an oral dose survives the gut wall. A low Fg is why some
-- oral CYP3A4 substrates jump many-fold with an inhibitor and IV ones do not.
CREATE TABLE IF NOT EXISTS ingredient_gut_availability (
    ingredient_id      TEXT PRIMARY KEY REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    fg_model           NUMERIC(6, 4),
    fg_observed        NUMERIC(6, 4),
    fh_hepatic         NUMERIC(6, 4),
    is_pgp_substrate   BOOLEAN,
    fm_cyp3a4          NUMERIC(6, 4),
    evidence_type      TEXT,
    source             TEXT NOT NULL,
    source_date        TEXT,
    reviewed_by        TEXT,
    reviewed_on        DATE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- IR / IC: how completely a perpetrator shuts down (or induces) an enzyme,
-- on a 0-1 scale. "Strong" and "moderate" are labels; these are the numbers.
CREATE TABLE IF NOT EXISTS perpetrator_effect_strength (
    strength_id        SERIAL PRIMARY KEY,
    ingredient_id      TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    enzyme             TEXT NOT NULL,
    role               TEXT NOT NULL CHECK (role IN ('inhibitor', 'inducer')),
    value_single       NUMERIC(6, 4),
    value_monte_carlo  NUMERIC(6, 4),
    ci_95              TEXT,
    evidence_type      TEXT,
    source             TEXT NOT NULL,
    source_date        TEXT,
    reviewed_by        TEXT,
    reviewed_on        DATE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ingredient_id, enzyme, role)
);

-- Observed AUC ratios from clinical studies: what a pair actually did in
-- people. These are for checking a predicted interaction against reality.
CREATE TABLE IF NOT EXISTS ddi_observed_aucr (
    aucr_id               SERIAL PRIMARY KEY,
    object_ingredient_id  TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    perp_ingredient_id    TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    object_route          TEXT,
    perp_route            TEXT,
    observed_aucr         NUMERIC(8, 3) NOT NULL,
    range_note            TEXT,
    evidence_type         TEXT,
    primary_reference     TEXT NOT NULL,
    compilation_source    TEXT NOT NULL,
    reviewed_by           TEXT,
    reviewed_on           DATE,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (object_ingredient_id, perp_ingredient_id, object_route, perp_route, primary_reference)
);

-- Measured activity of an ingredient against one enzyme, transporter or other
-- protein: IC50, Ki, % inhibition, or an explicit "tested, nothing found".
-- A row with no value is still evidence -- it says the pair WAS looked at.
CREATE TABLE IF NOT EXISTS ingredient_target_constants (
    constant_id        SERIAL PRIMARY KEY,
    ingredient_id      TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    target_label       TEXT NOT NULL,          -- CYP3A4, P-gp, OATP1B1, ...
    molecule_chembl_id TEXT,
    target_chembl_id   TEXT,
    evidence_grade     TEXT NOT NULL,
    measurement        TEXT,                   -- IC50, Ki, Inhibition, ...
    relation           TEXT,                   -- =, >, <, >=
    value              NUMERIC(20, 6),
    units              TEXT,
    pchembl            NUMERIC(6, 2),
    verdict_text       TEXT,                   -- "Not active", where the depositor said so
    assay_description  TEXT,
    assay_type         TEXT,
    assay_chembl_id    TEXT,
    paper_chembl_id    TEXT,
    journal            TEXT,
    publication_year   INTEGER,
    validity_flag      TEXT,
    depositor_comment  TEXT,
    chembl_record_count INTEGER,
    needs_human_check  BOOLEAN NOT NULL DEFAULT FALSE,
    check_reason       TEXT,
    source             TEXT NOT NULL,
    source_date        TEXT,
    reviewed_by        TEXT,
    reviewed_on        DATE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_metabolic_fraction_ing ON ingredient_metabolic_fraction (ingredient_id);
CREATE INDEX IF NOT EXISTS idx_perp_strength_ing ON perpetrator_effect_strength (ingredient_id);
CREATE INDEX IF NOT EXISTS idx_observed_aucr_pair ON ddi_observed_aucr (object_ingredient_id, perp_ingredient_id);
CREATE INDEX IF NOT EXISTS idx_target_constants_ing ON ingredient_target_constants (ingredient_id);
CREATE INDEX IF NOT EXISTS idx_target_constants_target ON ingredient_target_constants (target_label);
CREATE INDEX IF NOT EXISTS idx_target_constants_check ON ingredient_target_constants (needs_human_check) WHERE needs_human_check;
