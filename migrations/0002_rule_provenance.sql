-- Provenance on every clinical rule.
--
-- Two reasons, both load-bearing:
--  1. Clinical: a rule with no cited source and no named reviewer cannot be
--     defended to a clinician or a regulator.
--  2. Commercial: some reference data is free for development but not for a
--     product that is sold. When that line is crossed, one query has to be
--     able to list the rules that must be replaced:
--       SELECT count(*) FROM ddi_evidence_rules WHERE license ILIKE '%NC%';

DO $$
DECLARE
    t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'ddi_evidence_rules',
        'nice_review_rules',
        'ingredient_organ_toxicity',
        'ingredient_renal_thresholds',
        'ingredient_qt_serotonin_registry',
        'ingredient_pregnancy_risks'
    ]
    LOOP
        IF to_regclass(t) IS NOT NULL THEN
            EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS source TEXT', t);
            EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS license TEXT', t);
            EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS source_version TEXT', t);
            EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS imported_on DATE', t);
            EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS reviewed_by TEXT', t);
            EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS reviewed_on DATE', t);
        END IF;
    END LOOP;
END
$$;

-- Prohibited and restricted fixed-dose combinations (CDSCO). India-specific,
-- and not covered by any global interaction database.
CREATE TABLE IF NOT EXISTS banned_fdc_combinations (
    fdc_id          SERIAL PRIMARY KEY,
    ingredient_ids  TEXT[] NOT NULL,
    combination_text TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('prohibited', 'restricted')),
    order_reference TEXT,
    order_date      DATE,
    source          TEXT NOT NULL DEFAULT 'CDSCO',
    license         TEXT NOT NULL DEFAULT 'Government of India notification',
    source_version  TEXT,
    imported_on     DATE NOT NULL DEFAULT CURRENT_DATE,
    reviewed_by     TEXT,
    reviewed_on     DATE
);

CREATE INDEX IF NOT EXISTS idx_banned_fdc_ingredients
    ON banned_fdc_combinations USING GIN (ingredient_ids);
