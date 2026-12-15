"""
Seed the drug allergy classes.

Scope, stated plainly: these are CLASSIFICATIONS, not interaction rules. Saying
"amoxicillin is a penicillin" is reading the ATC tree (J01C = beta-lactam
antibacterials, penicillins), not a clinical judgement. That is why this can be
seeded without an external source.

Cross-reactivity is different and is kept in its own table at a lower severity:
whether a penicillin-allergic patient may react to a cephalosporin is a real
clinical question whose accepted answer has changed over time. Every row here
is written with reviewed_by = NULL, so coverage_report and the provenance
columns show it as awaiting a clinician's sign-off. Do not present these as
reviewed until someone has reviewed them.

    .venv/bin/python importers/seed_allergy_classes.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402

import config  # noqa: E402

SOURCE = "WHO ATC classification (ATC level 3/4 groupings)"

# (key, label, atc_prefixes, name_patterns, patient_terms, note)
CLASSES: list[tuple[str, str, list[str], list[str], list[str], str]] = [
    ("penicillin", "Penicillins",
     ["J01C"], ["penicillin", "amoxicillin", "ampicillin", "cloxacillin", "piperacillin"],
     ["penicillin", "pencillin", "amoxicillin", "augmentin", "ampicillin", "beta lactam", "betalactam"],
     "ATC J01C covers the penicillins, including the amoxicillin/clavulanate combinations that are among the most prescribed antibiotics in India."),

    ("cephalosporin", "Cephalosporins and other beta-lactams",
     ["J01D"], ["cef", "ceph", "meropenem", "imipenem", "ertapenem", "aztreonam"],
     ["cephalosporin", "cefixime", "ceftriaxone", "cefpodoxime", "cephalexin", "carbapenem"],
     "ATC J01D covers cephalosporins, carbapenems and monobactams."),

    ("sulfonamide", "Sulfonamides",
     ["J01E", "J01EE"], ["sulfamethoxazole", "sulfadiazine", "sulfasalazine", "cotrimoxazole", "trimethoprim and sulfa"],
     ["sulfa", "sulpha", "sulfa drugs", "sulphonamide", "sulfonamide", "cotrimoxazole", "septran", "bactrim"],
     "ATC J01E covers sulfonamides and trimethoprim combinations. Sulfa allergy is among the most commonly reported drug allergies."),

    ("macrolide", "Macrolides",
     ["J01FA"], ["erythromycin", "azithromycin", "clarithromycin", "roxithromycin"],
     ["macrolide", "erythromycin", "azithromycin", "clarithromycin", "azithral"],
     "ATC J01FA covers the macrolides."),

    ("quinolone", "Quinolones",
     ["J01M"], ["floxacin"],
     ["quinolone", "fluoroquinolone", "ciprofloxacin", "levofloxacin", "ofloxacin", "norfloxacin"],
     "ATC J01M covers the quinolone antibacterials."),

    ("tetracycline", "Tetracyclines",
     ["J01A"], ["cycline"],
     ["tetracycline", "doxycycline", "minocycline"],
     "ATC J01A covers the tetracyclines."),

    ("aminoglycoside", "Aminoglycosides",
     ["J01G"], ["gentamicin", "amikacin", "tobramycin", "streptomycin", "neomycin"],
     ["aminoglycoside", "gentamicin", "amikacin", "streptomycin"],
     "ATC J01G covers the aminoglycoside antibacterials."),

    ("nsaid", "NSAIDs",
     ["M01A", "N02BA"], ["diclofenac", "ibuprofen", "aceclofenac", "naproxen", "indomethacin",
                         "ketorolac", "mefenamic", "piroxicam", "etoricoxib", "nimesulide", "aspirin"],
     ["nsaid", "nsaids", "painkiller", "diclofenac", "ibuprofen", "aspirin", "aceclofenac",
      "brufen", "combiflam", "voveran"],
     "ATC M01A covers the anti-inflammatory NSAIDs and N02BA the salicylates. NSAIDs are the most prescribed analgesic group in Indian orthopaedic and general practice."),

    ("opioid", "Opioids",
     ["N02A"], ["morphine", "tramadol", "codeine", "fentanyl", "buprenorphine", "pethidine"],
     ["opioid", "morphine", "tramadol", "codeine", "fentanyl"],
     "ATC N02A covers the opioid analgesics."),

    ("statin", "Statins",
     ["C10AA"], ["statin"],
     ["statin", "atorvastatin", "rosuvastatin", "simvastatin"],
     "ATC C10AA covers the HMG-CoA reductase inhibitors."),

    ("ace_inhibitor", "ACE inhibitors",
     ["C09A", "C09B"], ["pril"],
     ["ace inhibitor", "enalapril", "ramipril", "lisinopril", "captopril"],
     "ATC C09A/C09B cover the ACE inhibitors. Angioedema and cough are the usual reported reactions."),

    ("iodinated_contrast", "Iodinated contrast media",
     ["V08A"], ["iohexol", "iopamidol", "ioversol", "diatrizo"],
     ["contrast", "iodine", "iodinated contrast", "dye"],
     "ATC V08A covers the iodinated contrast media used in CT and angiography."),
]

# Cross-class reactions. Deliberately conservative, and every row is unreviewed.
CROSS: list[tuple[str, str, str, str]] = [
    ("penicillin", "cephalosporin", "Moderate",
     "Penicillin and cephalosporin cross-reactivity is possible but far less common than once taught, and varies with side-chain similarity rather than class alone. Confirm what the reaction actually was before avoiding the whole class."),
    ("cephalosporin", "penicillin", "Moderate",
     "As above, in the other direction."),
    ("nsaid", "nsaid", "Major",
     "A reaction to one NSAID often extends to others through COX-1 inhibition rather than an immune response to the specific molecule."),
    ("sulfonamide", "sulfonamide", "Major",
     "Reported sulfa allergy usually refers to sulfonamide antibacterials. Non-antibiotic sulfonamides such as furosemide and sulfonylureas are a different question and are not grouped here."),
]


def main() -> int:
    with psycopg.connect(config.DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('allergy_classes') IS NOT NULL")
            if not cur.fetchone()[0]:
                print("allergy_classes does not exist. Run: .venv/bin/python migrate.py",
                      file=sys.stderr)
                return 1

            cur.executemany(
                """
                INSERT INTO allergy_classes
                    (allergy_key, label, atc_prefixes, name_patterns, patient_terms,
                     clinical_note, source, license, source_version)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (allergy_key) DO UPDATE SET
                    label = EXCLUDED.label,
                    atc_prefixes = EXCLUDED.atc_prefixes,
                    name_patterns = EXCLUDED.name_patterns,
                    patient_terms = EXCLUDED.patient_terms,
                    clinical_note = EXCLUDED.clinical_note
                """,
                [(k, lbl, pre, names, terms, note, SOURCE,
                  "WHO ATC index, free to use with attribution", "ATC 2026")
                 for k, lbl, pre, names, terms, note in CLASSES],
            )
            cur.executemany(
                """
                INSERT INTO allergy_cross_reactions
                    (allergy_key, cross_class_key, severity, clinical_note, source)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (allergy_key, cross_class_key) DO UPDATE SET
                    severity = EXCLUDED.severity,
                    clinical_note = EXCLUDED.clinical_note
                """,
                [(a, b, sev, note, "ARPA seed, awaiting clinical review")
                 for a, b, sev, note in CROSS],
            )

            cur.execute("SELECT COUNT(*) FROM allergy_classes")
            n_cls = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM allergy_cross_reactions")
            n_x = cur.fetchone()[0]

            # How many ingredients each class actually reaches, so the numbers
            # are real rather than assumed.
            cur.execute(
                """
                SELECT c.allergy_key, c.label, COUNT(DISTINCT i.ingredient_id)
                  FROM allergy_classes c
                  LEFT JOIN ingredients i
                    ON i.atc_code IS NOT NULL
                   AND EXISTS (SELECT 1 FROM unnest(c.atc_prefixes) p
                                WHERE i.atc_code LIKE p || '%')
                 GROUP BY c.allergy_key, c.label
                 ORDER BY 3 DESC
                """
            )
            rows = cur.fetchall()

    print(f"allergy classes      : {n_cls}")
    print(f"cross-class reactions: {n_x}")
    print("\ningredients reached by each class (via ATC prefix):")
    for key, label, n in rows:
        print(f"  {n:5,}  {label}")
    print("\nEvery row has reviewed_by = NULL: a clinician must sign these off")
    print("before ARPA should present them as reviewed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
