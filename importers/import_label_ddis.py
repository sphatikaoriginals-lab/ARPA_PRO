"""DDI rules taken from FDA prescribing information (openFDA drug labels).

Each row names the label (set_id) and quotes the sentence it rests on. Severity
follows the label's own wording, not textbook memory. Every row is stored with
reviewed_by = NULL: a clinician has NOT signed these off.

    .venv/bin/python importers/import_label_ddis.py      # re-runnable
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402

import config  # noqa: E402

REF = "FDA_LABEL"
SOURCE = "FDA prescribing information via openFDA"

# (drug a, drug b names, pathway, severity, grade, action, effect, management, label set_id, quote)
RULES = [
    ("Azathioprine", ["Allopurinol"], "Xanthine Oxidase Inhibition", "Major", "High", "Adjust Dose",
     "Allopurinol blocks azathioprine inactivation; azathioprine and 6-MP levels rise, with toxicity risk.",
     "Reduce azathioprine to about 1/3 to 1/4 of the usual dose; monitor blood counts.",
     "040d010a-b1b2-4db7-905d-8aa7f1bab0cd",
     "should have a dose reduction of azathioprine, to approximately 1/3 to 1/4 the usual dose"),
    ("Simvastatin", ["Gemfibrozil"], "Additive Myopathy / Rhabdomyolysis", "Contraindicated", "High", "Avoid",
     "Risk of myopathy and rhabdomyolysis is increased.",
     "Do not combine.",
     "00896fff-081d-4553-be8c-1999a8a73dda",
     "Concomitant use of cyclosporine, danazol, or gemfibrozil with simvastatin is contraindicated"),
    ("Verapamil", ["Metoprolol"], "PD Additive AV-Node / Negative Inotropic Effect", "Major", "Moderate", "Monitor Closely",
     "Additive slowing of heart rate and AV conduction, and reduced cardiac contractility.",
     "Monitor heart rate, ECG and blood pressure; take particular care with ventricular dysfunction or conduction disease.",
     "006cf920-04ae-0b53-cb91-85481972abc2",
     "may result in additive negative effects on heart rate, atrioventricular conduction and/or cardiac contractility"),
    ("Meropenem", ["Valproic acid", "Valproate sodium", "Divalproex sodium", "Magnesium valproate"],
     "PK Reduced Valproate Level", "Major", "High", "Avoid",
     "Valproate serum concentration falls, with risk of breakthrough seizures.",
     "Generally not recommended; prefer a non-carbapenem antibacterial if seizures are controlled on valproate.",
     "06d84c55-94ff-46e5-8477-b8881c12eb0a",
     "reduces the serum concentration of valproic acid potentially increasing the risk of breakthrough seizures"),
    ("Methotrexate", ["Trimethoprim"], "PD/PK Additive Antifolate Marrow Suppression", "Major", "Low", "Monitor Closely",
     "Bone marrow suppression may increase (reported rarely with trimethoprim/sulfamethoxazole).",
     "Avoid where an alternative exists; otherwise monitor blood counts closely.",
     "9ab8ce16-f7de-41d4-a4c8-1c742621b6d5",
     "has been reported rarely to increase bone marrow suppression in patients receiving methotrexate"),
    ("Rifampicin", ["Ethinylestradiol", "Ethinylestradiol betadex clathrate"],
     "PK Enzyme Induction (hormonal contraceptive)", "Major", "High", "Avoid",
     "Exposure to hormonal contraceptives falls; contraception may fail.",
     "Use non-hormonal contraception during rifampicin therapy.",
     "0391f1e1-70d4-4b15-8b58-055bb6a385b8",
     "Advise patients to change to non-hormonal methods of birth control during rifampin therapy"),
    ("Lithium", ["Hydrochlorothiazide"], "PK Reduced Renal Lithium Clearance", "Major", "High", "Adjust Dose",
     "Diuretics may increase serum lithium, with toxicity risk.",
     "Monitor serum lithium often and adjust the dose.",
     "01c4facd-ed79-4078-ba33-2044de372d0f",
     "Diuretics ... may increase lithium serum concentrations"),
    ("Metformin", ["Iohexol"], "Iodinated Contrast: Kidney Injury / Lactic Acidosis", "Major", "Moderate", "Separate Timing",
     "Intravascular iodinated contrast can acutely reduce renal function and lead to lactic acidosis.",
     "Stop metformin at or before imaging if eGFR 30-60, liver disease, alcoholism, heart failure or intra-arterial "
     "contrast; recheck eGFR 48 hours later.",
     "011de1a5-1ac0-4831-9e8d-26ec79ba2205",
     "has led to an acute decrease in renal function and the occurrence of lactic acidosis"),
    ("Phenytoin", ["Isoniazid"], "PK Raised Phenytoin Level", "Moderate", "Moderate", "Monitor Closely",
     "Isoniazid may increase phenytoin serum levels.",
     "Monitor phenytoin levels and signs of toxicity; adjust dose if needed.",
     "035a8d4e-2063-4240-83cb-d7eebcabe301",
     "Drugs that may increase phenytoin serum levels ... isoniazid"),
    ("Carbamazepine", ["Clarithromycin"], "CYP3A Inhibition", "Major", "High", "Adjust Dose",
     "Clarithromycin can raise carbamazepine plasma levels.",
     "Monitor carbamazepine levels and adjust dose, or choose another antibacterial.",
     "047bc284-060a-4db9-bf37-75d10f95a0a6",
     "macrolides (e.g., erythromycin, clarithromycin) ... increase plasma carbamazepine levels"),
    ("Spironolactone", ["Potassium chloride"], "PD Potassium Supplement Hyperkalemia", "Major", "High", "Monitor Closely",
     "May lead to severe hyperkalaemia.",
     "Avoid routine potassium supplements; monitor serum potassium.",
     "0347c155-4164-46bb-a554-2d5b96489b6f",
     "potassium supplementation or drugs that can increase potassium may lead to severe hyperkalemia"),
]


def main() -> int:
    added = 0
    missing: list[str] = []
    with psycopg.connect(config.DATABASE_URL) as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO scientific_references (ref_code, title, organization, category, citation_text, url)
            VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (ref_code) DO NOTHING
            """,
            (REF, "FDA Prescribing Information (drug labels)", "U.S. Food and Drug Administration",
             "PK_REGULATORY", "FDA drug labeling, retrieved through openFDA.",
             "https://api.fda.gov/drug/label.json"),
        )

        def ingredient(name: str) -> str | None:
            cur.execute("SELECT ingredient_id FROM ingredients WHERE generic_name = %s", (name,))
            row = cur.fetchone()
            return row[0] if row else None

        for a, others, path, sev, grade, action, effect, mgmt, set_id, quote in RULES:
            id_a = ingredient(a)
            for b in others:
                id_b = ingredient(b)
                if not id_a or not id_b:
                    missing.append(f"{a} + {b}")
                    continue
                cur.execute(
                    """
                    INSERT INTO ddi_evidence_rules
                        (ingredient_a_id, ingredient_b_id, object_role, pathway_or_class, severity,
                         evidence_grade, evidence_basis, actionability, expected_effect,
                         clinical_management, ref_code, source, license, source_version, imported_on)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,CURRENT_DATE)
                    ON CONFLICT (ingredient_a_id, ingredient_b_id, pathway_or_class) DO UPDATE SET
                        severity = EXCLUDED.severity, evidence_grade = EXCLUDED.evidence_grade,
                        evidence_basis = EXCLUDED.evidence_basis, expected_effect = EXCLUDED.expected_effect,
                        clinical_management = EXCLUDED.clinical_management, actionability = EXCLUDED.actionability
                    """,
                    (id_a, id_b, f"{a} with {b}", path, sev, grade,
                     f'FDA label (not yet clinician reviewed): "{quote}"', action, effect, mgmt, REF,
                     SOURCE, "openFDA, public domain (CC0)", f"set_id {set_id}"),
                )
                added += 1
    print(f"rules written: {added}")
    if missing:
        print("ingredient not in database, rule NOT written:", ", ".join(missing))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
