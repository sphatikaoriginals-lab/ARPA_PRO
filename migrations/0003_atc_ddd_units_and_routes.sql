-- WHO publishes some DDDs with no route, and one with no unit.
--
-- Checked against the WHO ATC/DDD Index (atcddd.fhi.no, page updated
-- 2026-01-20): S01EB01 pilocarpine is listed as "0.4 ml" with the Adm.R column
-- blank, and S01EB01 also carries "0.285" with the unit column blank for the
-- lamella form. S01EC03 dorzolamide and S01EC04 brinzolamide are likewise
-- "0.3 ml" and "0.2 ml" with no route. These are eye drops: for S01
-- ophthalmologicals WHO leaves the route implicit in the class.
--
-- So data_sources/who_atc/who_atc_ddd.csv is NOT wrong -- it reproduces WHO
-- faithfully. What was wrong is this schema: ddd_unit and adm_route were
-- NOT NULL, so nine real DDDs could not be represented and the importer
-- rejected them (logs/who_atc_import.log: bad_ddd=9). Allow the blanks.

ALTER TABLE who_atc_ddd ALTER COLUMN ddd_unit  DROP NOT NULL;
ALTER TABLE who_atc_ddd ALTER COLUMN adm_route DROP NOT NULL;

-- The source mixes short WHO route codes (O, P, R) with free text
-- ('oral aerosol', 's.c. implant') and spells inhalation four different ways,
-- so adm_route cannot be grouped or filtered on. route_code is one vocabulary.
ALTER TABLE who_atc_ddd ADD COLUMN IF NOT EXISTS route_code TEXT;

-- DDDs arrive in g, mg and mcg, so they cannot be compared or ranked as they
-- stand. ddd_mg is the same quantity in milligrams, NULL where the unit is not
-- a mass (ml, U, MU, TU, LSU, mmol, tablet) -- never invent a conversion for
-- those: a unit of biological activity is not a mass.
ALTER TABLE who_atc_ddd ADD COLUMN IF NOT EXISTS ddd_mg NUMERIC(14, 6);
ALTER TABLE who_atc_ddd ADD COLUMN IF NOT EXISTS unit_class TEXT;

CREATE INDEX IF NOT EXISTS idx_who_atc_ddd_route ON who_atc_ddd (route_code);
CREATE INDEX IF NOT EXISTS idx_who_atc_ddd_mg    ON who_atc_ddd (atc_code, ddd_mg);

COMMENT ON COLUMN who_atc_ddd.adm_route  IS 'Route exactly as WHO publishes it; NULL where WHO leaves it blank.';
COMMENT ON COLUMN who_atc_ddd.route_code IS 'Normalised route vocabulary. Inhalation forms stay apart: tobramycin''s DDD differs between solution and powder.';
COMMENT ON COLUMN who_atc_ddd.ddd_mg     IS 'DDD in milligrams. NULL when the unit is not a mass.';
