-- The PDF calls these 214 "missing from the ARPA_Pro India list", meaning the
-- spreadsheet -- not the database. 190 of them are already ingredients here and
-- 154 already have products (favipiravir has 122). A flat worklist hides that,
-- so each row now says what ARPA actually holds and what is left to do.
ALTER TABLE ingredient_candidates
    ADD COLUMN IF NOT EXISTS arpa_ingredient_id TEXT REFERENCES ingredients(ingredient_id),
    ADD COLUMN IF NOT EXISTS arpa_product_count INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS gap TEXT;   -- products_exist | ingredient_only | absent
