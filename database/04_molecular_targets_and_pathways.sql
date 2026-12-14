-- ============================================================================
-- ARPA_Pro Phase 5: Molecular Targets, UniProt Proteins & Biological Pathways
-- Sources: EMBL-EBI ChEMBL 37 (CC BY-SA 3.0) + Reactome Human Pathways
-- ============================================================================

CREATE TABLE IF NOT EXISTS biological_targets (
    target_id            TEXT PRIMARY KEY,          -- e.g., CHEMBL203
    chembl_target_id     TEXT UNIQUE,
    pref_name            TEXT NOT NULL,
    target_type          TEXT NOT NULL,             -- SINGLE PROTEIN, PROTEIN COMPLEX, PROTEIN FAMILY, etc.
    target_class         TEXT NOT NULL CHECK (
                             target_class IN (
                                 'RECEPTOR',
                                 'NUCLEAR_RECEPTOR',
                                 'ION_CHANNEL',
                                 'TRANSPORTER',
                                 'ENZYME',
                                 'STRUCTURAL_OR_OTHER'
                             )
                         ),
    organism             TEXT NOT NULL DEFAULT 'Homo sapiens',
    is_human             BOOLEAN NOT NULL DEFAULT TRUE,
    tax_id               INTEGER,
    primary_uniprot_id   TEXT,
    primary_gene_symbol  TEXT,
    ec_number            TEXT,
    source               TEXT NOT NULL DEFAULT 'ChEMBL_37',
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Multi-subunit receptors, ion channels, and protein families map to multiple UniProt accessions
CREATE TABLE IF NOT EXISTS target_protein_components (
    component_row_id     SERIAL PRIMARY KEY,
    target_id            TEXT NOT NULL REFERENCES biological_targets(target_id) ON DELETE CASCADE,
    uniprot_accession    TEXT NOT NULL,
    gene_symbol          TEXT,
    protein_name         TEXT,
    component_type       TEXT,
    relationship         TEXT,
    ec_number            TEXT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (target_id, uniprot_accession)
);

-- Curated Drug -> Target Mechanisms of Action linked to arpa_pro ingredients
CREATE TABLE IF NOT EXISTS ingredient_target_actions (
    action_id            SERIAL PRIMARY KEY,
    ingredient_id        TEXT NOT NULL REFERENCES ingredients(ingredient_id) ON DELETE CASCADE,
    target_id            TEXT NOT NULL REFERENCES biological_targets(target_id) ON DELETE CASCADE,
    molecule_chembl_id   TEXT,
    action_type          TEXT NOT NULL,             -- INHIBITOR, ANTAGONIST, AGONIST, BLOCKER, MODULATOR, etc.
    mechanism_of_action  TEXT NOT NULL,
    direct_interaction   BOOLEAN,
    molecular_mechanism  BOOLEAN,
    disease_efficacy     BOOLEAN,
    max_phase            NUMERIC(3, 1),
    selectivity_comment  TEXT,
    binding_site_name    TEXT,
    match_method         TEXT NOT NULL,             -- EXACT_NAME, SYNONYM, ATC, BASE_SALT
    evidence_source      TEXT NOT NULL DEFAULT 'ChEMBL_37',
    ref_code             TEXT NOT NULL REFERENCES scientific_references(ref_code),
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ingredient_id, target_id, action_type)
);

-- Human metabolic & signaling pathways (seeded from ChEMBL Reactome xrefs, extensible via Reactome bulk)
CREATE TABLE IF NOT EXISTS biological_pathways (
    pathway_id           TEXT PRIMARY KEY,          -- e.g., R-HSA-140877
    pathway_name         TEXT NOT NULL,
    superpathway         TEXT,
    organ_system         TEXT,
    organism             TEXT NOT NULL DEFAULT 'Homo sapiens',
    source               TEXT NOT NULL DEFAULT 'Reactome',
    url                  TEXT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS target_pathways (
    target_id            TEXT NOT NULL REFERENCES biological_targets(target_id) ON DELETE CASCADE,
    pathway_id           TEXT NOT NULL REFERENCES biological_pathways(pathway_id) ON DELETE CASCADE,
    uniprot_accession    TEXT,
    source               TEXT NOT NULL DEFAULT 'Reactome',
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (target_id, pathway_id)
);

CREATE INDEX IF NOT EXISTS idx_bio_targets_class ON biological_targets (target_class, is_human);
CREATE INDEX IF NOT EXISTS idx_bio_targets_uniprot ON biological_targets (primary_uniprot_id);
CREATE INDEX IF NOT EXISTS idx_target_comp_uniprot ON target_protein_components (uniprot_accession);
CREATE INDEX IF NOT EXISTS idx_target_comp_gene ON target_protein_components (gene_symbol);
CREATE INDEX IF NOT EXISTS idx_ing_target_ing ON ingredient_target_actions (ingredient_id);
CREATE INDEX IF NOT EXISTS idx_ing_target_target ON ingredient_target_actions (target_id);
CREATE INDEX IF NOT EXISTS idx_target_pathways_pathway ON target_pathways (pathway_id);