CREATE TABLE IF NOT EXISTS ingredient_clinical_metadata (
    clinical_id           SERIAL PRIMARY KEY,
    ingredient_id         TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    snomed_substance_id   TEXT,
    substance_description TEXT,
    toxicity              TEXT,
    therapeutic_role      TEXT,
    indication            TEXT,
    contraindication      TEXT,
    drug_interactions     TEXT,
    drug_classification   TEXT,
    regulatory_source     TEXT,
    smiles                TEXT,
    inchi                 TEXT,
    iupac_name            TEXT,
    source                TEXT NOT NULL DEFAULT 'NRCeS_CDCI',
    last_updated_on       TEXT,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ingredient_id, source)
);

CREATE TABLE IF NOT EXISTS generic_clinical_profiles (
    nrces_generic_id      TEXT PRIMARY KEY,
    generic_name          TEXT NOT NULL,
    ingredient_ids        TEXT[] NOT NULL DEFAULT '{}',
    is_combination        BOOLEAN NOT NULL DEFAULT FALSE,
    therapeutic_role      TEXT,
    indication            TEXT,
    contraindication      TEXT,
    drug_interactions     TEXT,
    drug_classification   TEXT,
    regulatory_source     TEXT,
    source                TEXT NOT NULL DEFAULT 'NRCeS_CDCI',
    last_updated_on       TEXT,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ing_clinical_ingredient
    ON ingredient_clinical_metadata (ingredient_id);

CREATE INDEX IF NOT EXISTS idx_gen_clinical_ingredients_gin
    ON generic_clinical_profiles USING GIN (ingredient_ids);

CREATE INDEX IF NOT EXISTS idx_ing_clinical_fts
    ON ingredient_clinical_metadata
    USING GIN (
        to_tsvector(
            'english',
            COALESCE(indication, '') || ' ' ||
            COALESCE(contraindication, '') || ' ' ||
            COALESCE(drug_interactions, '') || ' ' ||
            COALESCE(toxicity, '')
        )
    );

CREATE INDEX IF NOT EXISTS idx_gen_clinical_fts
    ON generic_clinical_profiles
    USING GIN (
        to_tsvector(
            'english',
            COALESCE(indication, '') || ' ' ||
            COALESCE(contraindication, '') || ' ' ||
            COALESCE(drug_interactions, '')
        )
    );
