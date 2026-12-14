CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- TABLE 1: DRUG PRODUCTS
CREATE TABLE IF NOT EXISTS drug_products (
    product_id TEXT PRIMARY KEY,
    brand_name CITEXT NOT NULL,
    manufacturer TEXT,
    product_type TEXT,
    dosage_form TEXT,
    pack_size TEXT,
    prescription_status TEXT,
    market_status TEXT NOT NULL DEFAULT 'Unknown',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- TABLE 2: INGREDIENTS (API Master)
CREATE TABLE IF NOT EXISTS ingredients (
    ingredient_id TEXT PRIMARY KEY,
    generic_name CITEXT NOT NULL,
    preferred_name CITEXT NOT NULL,
    molecular_formula TEXT,
    molecular_weight NUMERIC(12, 4),
    pubchem_cid TEXT,
    atc_code TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- TABLE 3: PRODUCT INGREDIENTS
CREATE TABLE IF NOT EXISTS product_ingredients (
    product_id TEXT NOT NULL,
    ingredient_id TEXT NOT NULL,
    strength_value NUMERIC(12, 4) NOT NULL,
    strength_unit TEXT NOT NULL,
    basis TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,

    PRIMARY KEY (
        product_id,
        ingredient_id,
        strength_value,
        strength_unit,
        basis
    ),

    FOREIGN KEY (product_id)
        REFERENCES drug_products(product_id)
        ON DELETE CASCADE,

    FOREIGN KEY (ingredient_id)
        REFERENCES ingredients(ingredient_id)
        ON DELETE RESTRICT,

    CHECK (strength_value > 0)
);

-- TABLE 4: DRUG IDENTIFIERS
CREATE TABLE IF NOT EXISTS drug_identifiers (
    identifier_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    identifier_type CITEXT NOT NULL,
    identifier_value CITEXT NOT NULL,
    source TEXT,

    CHECK (entity_type IN ('product', 'ingredient')),

    UNIQUE (
        entity_type,
        entity_id,
        identifier_type,
        identifier_value
    )
);

-- TABLE 5: DRUG SYNONYMS
CREATE TABLE IF NOT EXISTS drug_synonyms (
    synonym_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    synonym CITEXT NOT NULL,
    synonym_type TEXT,
    language TEXT NOT NULL DEFAULT 'English',

    CHECK (entity_type IN ('product', 'ingredient')),

    UNIQUE (entity_type, entity_id, synonym)
);

-- TABLE 6: DRUG FORMULATIONS
CREATE TABLE IF NOT EXISTS drug_formulations (
    formulation_id TEXT PRIMARY KEY,
    product_id TEXT NOT NULL,
    release_type TEXT,
    dosage_form TEXT NOT NULL,
    route TEXT,
    coating TEXT,
    description TEXT,

    FOREIGN KEY (product_id)
        REFERENCES drug_products(product_id)
        ON DELETE CASCADE
);

-- STANDARD INDEXES
CREATE INDEX IF NOT EXISTS idx_brand_name ON drug_products(brand_name);
CREATE INDEX IF NOT EXISTS idx_generic_name ON ingredients(generic_name);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ingredients_pubchem_cid
    ON ingredients(pubchem_cid) WHERE pubchem_cid IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_ingredients_atc_code ON ingredients(atc_code);
CREATE INDEX IF NOT EXISTS idx_product_ingredient ON product_ingredients(ingredient_id);
CREATE INDEX IF NOT EXISTS idx_identifier_lookup ON drug_identifiers(identifier_type, identifier_value);
CREATE INDEX IF NOT EXISTS idx_identifier_entity ON drug_identifiers(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_synonym_lookup ON drug_synonyms(synonym);
CREATE INDEX IF NOT EXISTS idx_formulation_product ON drug_formulations(product_id);

-- FUZZY SEARCH INDEXES (for spelling-tolerant medicine lookup)
CREATE INDEX IF NOT EXISTS idx_products_brand_trgm
    ON drug_products USING gin (LOWER(brand_name::text) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_synonyms_trgm
    ON drug_synonyms USING gin (LOWER(synonym::text) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_ingredients_generic_trgm
    ON ingredients USING gin (LOWER(generic_name::text) gin_trgm_ops);