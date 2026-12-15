-- Drug allergy checking.
--
-- Until now ARPA had none at all: PatientContext carried no allergy field, so
-- a penicillin-allergic patient prescribed Augmentin raised nothing. That is
-- the most recognisable prescribing error there is, and the UI was showing an
-- "Allergy:" line in the patient bar while checking nothing against it.
--
-- Classes are keyed on ATC prefixes rather than a drug list, because ATC is
-- already a pharmacological classification and 3,558 of the 4,840 ingredients
-- carry a code. An external class vocabulary (RxClass EPC) would be more
-- precise and should replace this later; the atc_prefixes design means that
-- swap does not change the engine.

CREATE TABLE IF NOT EXISTS allergy_classes (
    allergy_key     TEXT PRIMARY KEY,
    label           TEXT NOT NULL,
    -- Any ingredient whose ATC code starts with one of these belongs to the class.
    atc_prefixes    TEXT[] NOT NULL,
    -- Names matched directly, for ingredients that carry no ATC code.
    name_patterns   TEXT[] NOT NULL DEFAULT '{}',
    patient_terms   TEXT[] NOT NULL DEFAULT '{}',   -- what a patient or doctor types
    clinical_note   TEXT NOT NULL,
    source          TEXT NOT NULL,
    license         TEXT,
    source_version  TEXT,
    imported_on     DATE NOT NULL DEFAULT CURRENT_DATE,
    reviewed_by     TEXT,
    reviewed_on     DATE
);

-- Cross-reactivity between classes. Kept SEPARATE from membership on purpose:
-- "amoxicillin is a penicillin" is classification, but "a penicillin-allergic
-- patient may react to a cephalosporin" is a clinical judgement whose accepted
-- risk has changed considerably over the years. ARPA therefore reports these
-- at a lower severity, says they are cross-class, and every row needs a
-- clinician's sign-off before it should be trusted in practice.
CREATE TABLE IF NOT EXISTS allergy_cross_reactions (
    allergy_key       TEXT NOT NULL REFERENCES allergy_classes(allergy_key) ON DELETE CASCADE,
    cross_class_key   TEXT NOT NULL REFERENCES allergy_classes(allergy_key) ON DELETE CASCADE,
    severity          TEXT NOT NULL CHECK (severity IN ('Major', 'Moderate')),
    clinical_note     TEXT NOT NULL,
    source            TEXT NOT NULL,
    reviewed_by       TEXT,
    reviewed_on       DATE,
    PRIMARY KEY (allergy_key, cross_class_key)
);

CREATE INDEX IF NOT EXISTS idx_allergy_prefixes ON allergy_classes USING GIN (atc_prefixes);
CREATE INDEX IF NOT EXISTS idx_allergy_terms    ON allergy_classes USING GIN (patient_terms);

COMMENT ON TABLE allergy_classes IS
  'Drug allergy groups keyed on ATC prefixes. reviewed_by NULL means no clinician has signed this row off yet.';
