-- ===========================================================================
-- Reference material read out of the six ARPA_Pro PDFs (15-28 December 2026):
--   * per-ATC-code drug cards (ADRs, DDI, PK/PD, organ toxicity, food)
--   * excipient and food allergens by ATC code
--   * 214 medicines missing from the ARPA India list, as a review worklist
--   * the hepatic toxicity model's protein and gate tables
--
-- Only the allergen table fires an alert. The cards are reference text: the
-- source PDFs say in their own words that most rows are general pharmacology
-- knowledge and were not checked line by line, so they must not drive a
-- severity. reviewed_by is NULL on everything here.
-- ===========================================================================

-- One card per ATC code per source document. 92 codes appear in two PDFs and
-- both readings are kept, because they were written from different sources.
CREATE TABLE IF NOT EXISTS atc_safety_cards (
    card_id          SERIAL PRIMARY KEY,
    atc_code         TEXT NOT NULL,
    drug_name        TEXT NOT NULL,
    status_note      TEXT,              -- "Ingredients: full list", "Limited data"
    evidence_grade   TEXT,              -- "Evidence A"/"B"/"C" where the source gave one
    route            TEXT,
    ingredients_text TEXT,
    adrs             TEXT,
    ddi_text         TEXT,
    pk_pd            TEXT,
    organ_toxicity   TEXT,
    food_allergy     TEXT,
    food_interaction TEXT,
    source_text      TEXT,              -- the card's own Source line
    source_document  TEXT NOT NULL,
    reviewed_by      TEXT,
    reviewed_on      DATE,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (atc_code, source_document)
);

-- Excipient and food allergens, keyed by ATC code.
--   action 'contraindicated' | 'monitor' | 'trace_possible' | 'high_sensitivity_only'
--          | 'ask' | 'not_a_reason'
-- 'not_a_reason' exists because one row says a named allergen is NOT a reason to
-- avoid the drug (shellfish allergy is not iodine allergy). Loading that as an
-- alert would invent a contraindication, so it is stored and shown as the
-- reassurance it is.
CREATE TABLE IF NOT EXISTS atc_excipient_allergens (
    allergen_id     SERIAL PRIMARY KEY,
    atc_code        TEXT NOT NULL,
    allergen        TEXT NOT NULL,
    patient_terms   TEXT[] NOT NULL DEFAULT '{}',
    confidence      TEXT NOT NULL CHECK (confidence IN ('confirmed', 'likely')),
    action          TEXT NOT NULL CHECK (action IN (
                        'contraindicated', 'monitor', 'trace_possible',
                        'high_sensitivity_only', 'ask', 'not_a_reason')),
    note            TEXT NOT NULL,
    source_document TEXT NOT NULL,
    reviewed_by     TEXT,
    reviewed_on     DATE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (atc_code, allergen, source_document)
);

-- Medicines on a 769-item checklist that ARPA's India list does not hold.
-- A worklist, NOT ingredients: a name that resolves with no safety data behind
-- it would make every check read "no rule matched", which looks like "safe".
-- Forms and strengths are unverified against Indian labels and must not be
-- used for dosing.
CREATE TABLE IF NOT EXISTS ingredient_candidates (
    candidate_id        SERIAL PRIMARY KEY,
    list_number         INTEGER,
    medicine_name       TEXT NOT NULL,
    therapeutic_area    TEXT,
    usual_form_strength TEXT,
    atc_codes           TEXT[] NOT NULL DEFAULT '{}',
    atc_in_who_list     BOOLEAN NOT NULL DEFAULT FALSE,
    no_who_code         BOOLEAN NOT NULL DEFAULT FALSE,
    india_sale_unconfirmed BOOLEAN NOT NULL DEFAULT FALSE,
    strengths_verified  BOOLEAN NOT NULL DEFAULT FALSE,
    status              TEXT NOT NULL DEFAULT 'awaiting_review',
    source_document     TEXT NOT NULL,
    reviewed_by         TEXT,
    reviewed_on         DATE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (medicine_name, source_document)
);

-- The hepatic toxicity model's own reference tables. The source calls itself an
-- uncalibrated research framework and not validated clinical software; these
-- rows describe an engine that does not exist yet and fire nothing.
CREATE TABLE IF NOT EXISTS hepatic_model_proteins (
    protein_id      SERIAL PRIMARY KEY,
    protein         TEXT NOT NULL,
    gene            TEXT,
    kind            TEXT NOT NULL,     -- transporter | channel | enzyme | receptor
    location        TEXT,
    phase           TEXT,              -- I | II | regulatory | execution
    does_what       TEXT,
    if_inhibited    TEXT,
    data_source     TEXT,              -- where a K would come from, and how sparse
    source_document TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (protein, source_document)
);

CREATE TABLE IF NOT EXISTS hepatic_model_gates (
    gate_code       TEXT PRIMARY KEY,  -- G0 .. G17
    gate_name       TEXT NOT NULL,
    stage           TEXT,              -- Delivery, Uptake, Transformation, ...
    splits_into     TEXT,
    formula         TEXT,
    flags_when      TEXT,
    source_document TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_atc_cards_code ON atc_safety_cards (atc_code);
CREATE INDEX IF NOT EXISTS idx_atc_allergens_code ON atc_excipient_allergens (atc_code);
CREATE INDEX IF NOT EXISTS idx_atc_allergens_allergen ON atc_excipient_allergens (allergen);
CREATE INDEX IF NOT EXISTS idx_candidates_name ON ingredient_candidates (lower(medicine_name));
