-- fm (the share of clearance through one enzyme) is not a single agreed number.
-- The sheet carries several published estimates for the same drug, enzyme and
-- route -- midazolam CYP3A4 IV alone has five, from 0.536 to 0.802.
--
-- The first key (ingredient, enzyme, route) let the last row loaded overwrite
-- the rest, so four of those five vanished without a word. Key the source in
-- as well: every published estimate is kept, and a reader can see the spread
-- instead of one arbitrary winner.

ALTER TABLE ingredient_metabolic_fraction
    DROP CONSTRAINT IF EXISTS ingredient_metabolic_fraction_ingredient_id_enzyme_route_key;

DELETE FROM ingredient_metabolic_fraction;

ALTER TABLE ingredient_metabolic_fraction
    ADD CONSTRAINT ingredient_metabolic_fraction_unique_estimate
    UNIQUE (ingredient_id, enzyme, route, source);
