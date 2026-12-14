import json
import os
from dotenv import load_dotenv
import psycopg

load_dotenv()
DEFAULT_DB_URL = os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")
REF_CODE = "NICE_NG5_SMR"

# Tuple format:
# (rule_code, rule_name, category, severity, trigger_type, trigger_config, clinical_rationale, recommended_action)
NICE_NG5_RULES = [
    # --- 1. POLYPHARMACY (NICE NG5 / NHS SMR Criteria) ---
    (
        "NICE_POLY_10",
        "Severe Polypharmacy (10+ Active Medicines)",
        "POLYPHARMACY",
        "High",
        "DRUG_COUNT",
        {"min_active_ingredients": 10},
        "Prescriptions with 10 or more active medicines carry markedly elevated risks of adverse drug reactions, non-adherence, falls, and preventable hospital admissions (NICE NG5 / SMR priority cohort).",
        "Conduct a full Structured Medication Review (SMR): verify ongoing indication for each medicine, check renal/hepatic function, and evaluate deprescribing candidates.",
    ),
    (
        "NICE_POLY_05",
        "Polypharmacy Review Trigger (5+ Active Medicines)",
        "POLYPHARMACY",
        "Moderate",
        "DRUG_COUNT",
        {"min_active_ingredients": 5},
        "Taking 5 or more concurrent active ingredients increases drug-drug interaction complexity and pill burden, especially when Indian fixed-dose combinations (FDCs) mask individual salts.",
        "Review necessity, dosing schedule, and shared decision-making goals; simplify regimens where clinically appropriate.",
    ),

    # --- 2. THERAPEUTIC DUPLICATION ---
    (
        "NICE_DUP_SALT",
        "Exact Active Ingredient Duplication",
        "THERAPEUTIC_DUPLICATION",
        "High",
        "DUPLICATE_SALT",
        {"min_occurrences": 2},
        "The same active ingredient appears across multiple prescribed brands (frequently hidden inside Indian fixed-dose combinations such as paracetamol, diclofenac, or antihistamine combos), risking accidental overdose.",
        "Reconcile all brand compositions immediately, remove the duplicate product, and verify cumulative daily dose against maximum safe limits.",
    ),
    (
        "NICE_DUP_ATC4",
        "Same WHO ATC Level-4 Pharmacological Class Overlap",
        "THERAPEUTIC_DUPLICATION",
        "Moderate",
        "DUPLICATE_ATC4",
        {
            "atc_level": 4,
            "min_distinct_ingredients": 2,
            "exclude_prefixes": ["J04", "J05", "L01"],
        },
        "Two or more distinct molecules from the same WHO ATC Level-4 chemical/pharmacological subgroup (e.g., two NSAIDs, two PPIs, two statins, or two ARBs) rarely improve efficacy while multiplying toxicity.",
        "Confirm whether dual same-class therapy is intentional; otherwise consolidate to a single optimized agent at an appropriate dose.",
    ),

    # --- 3. ORGAN SAFETY & HIGH-RISK COMBINATIONS (NICE NG5 / SMR) ---
    (
        "NICE_TRIPLE_WHAMMY",
        "Triple Whammy Acute Kidney Injury (AKI) Risk",
        "ORGAN_SAFETY",
        "High",
        "ATC_COMBO",
        {
            "all_groups": [
                ["C09A", "C09B", "C09C", "C09D"],
                ["C03"],
                ["M01A"],
            ]
        },
        "Concurrent ACE inhibitor/ARB + Diuretic + systemic NSAID impairs both afferent and efferent glomerular autoregulation, causing a high incidence of acute kidney injury—especially during dehydration or intercurrent illness.",
        "Avoid systemic NSAIDs in this combination. Substitute paracetamol or topical analgesia; if essential, check baseline and 7-day serum creatinine/eGFR and electrolytes.",
    ),
    (
        "NICE_DUAL_RAAS",
        "Dual RAAS Blockade (ACE Inhibitor + ARB)",
        "ORGAN_SAFETY",
        "High",
        "ATC_COMBO",
        {
            "all_groups": [
                ["C09A", "C09B"],
                ["C09C", "C09D"],
            ]
        },
        "Combining an ACE inhibitor with an ARB offers no proven mortality benefit while significantly increasing risks of hyperkalemia, hypotension, and acute renal failure (NICE NG136 / NG5).",
        "Discontinue one RAAS blocker and optimize monotherapy (or switch to guideline-directed combination with CCB/thiazide/SGLT2i).",
    ),
    (
        "NICE_GI_BLEED_NSAID_ANTITHROMB",
        "Systemic NSAID + Antithrombotic GI Bleed Risk",
        "ORGAN_SAFETY",
        "High",
        "ATC_COMBO",
        {
            "all_groups": [
                ["M01A"],
                ["B01AA", "B01AE", "B01AF", "B01AC"],
            ],
            "mitigated_by_prefixes": ["A02BC"],
        },
        "Co-prescribing a systemic NSAID with an anticoagulant or antiplatelet sharply elevates upper gastrointestinal hemorrhage risk—a leading cause of preventable medication-related hospitalization in NICE SMR audits.",
        "Avoid systemic NSAIDs if possible. If clinically unavoidable, use the lowest dose for the shortest duration and co-prescribe PPI gastroprotection (prefer pantoprazole if on clopidogrel).",
    ),
    (
        "NICE_GI_BLEED_NSAID_STEROID",
        "Systemic NSAID + Systemic Corticosteroid Ulcer Risk",
        "ORGAN_SAFETY",
        "Moderate",
        "ATC_COMBO",
        {
            "all_groups": [
                ["M01A"],
                ["H02AB"],
            ],
            "mitigated_by_prefixes": ["A02BC"],
        },
        "Concurrent systemic NSAIDs and oral/parenteral corticosteroids synergistically increase peptic ulceration and GI bleeding risk by more than 4-fold.",
        "Avoid routine combination; if both are necessary, add PPI gastroprotection and limit treatment duration.",
    ),
    (
        "NICE_CNS_RESP_DEPRESSION",
        "Opioid + Benzodiazepine / Gabapentinoid CNS Depression",
        "ORGAN_SAFETY",
        "High",
        "ATC_COMBO",
        {
            "all_groups": [
                ["N02A"],
                ["N05BA", "N05CD", "N05CF", "N02BF", "N03AX12", "N03AX16"],
            ]
        },
        "Co-prescribing opioids with benzodiazepines, Z-drugs, or gabapentinoids (gabapentin/pregabalin) causes additive CNS and respiratory depression, falls, and overdose mortality.",
        "Avoid co-prescription unless strictly indicated with specialist oversight; establish a deprescribing/tapering plan and warn patient against sedation and alcohol.",
    ),
    (
        "NICE_ANTICOAG_ANTIPLATELET",
        "Oral Anticoagulant + Antiplatelet Bleeding Risk",
        "ORGAN_SAFETY",
        "High",
        "ATC_COMBO",
        {
            "all_groups": [
                ["B01AA", "B01AE", "B01AF"],
                ["B01AC"],
            ],
            "mitigated_by_prefixes": ["A02BC"],
        },
        "Combined anticoagulant and antiplatelet therapy substantially increases major GI and intracranial bleeding without clear benefit beyond specific post-ACS/stent windows.",
        "Confirm active cardiology indication and stop date for the antiplatelet; ensure PPI gastroprotection and monitor hemoglobin/renal function.",
    ),
    (
        "NICE_ANTICHOLINERGIC_BURDEN",
        "Cumulative Anticholinergic / Sedative Burden (2+ Agents)",
        "ORGAN_SAFETY",
        "Moderate",
        "ATC_MULTI_COUNT",
        {
            "prefixes": ["N06AA", "N05AA", "R06AA", "R06AB", "R06AD", "G04BD", "N04AA", "A03AA", "A03AB"],
            "min_distinct_ingredients": 2,
        },
        "Multiple anticholinergic agents (TCAs, 1st-generation antihistamines, bladder antimuscarinics, antispasmodics) compound risks of delirium, cognitive decline, urinary retention, constipation, and falls.",
        "Calculate Anticholinergic Burden (ACB) score and switch to lower-anticholinergic alternatives (e.g., 2nd-generation antihistamines or SSRIs).",
    ),

    # --- 4. HIGH-RISK MEDICATION MONITORING (APINCH / NICE SMR) ---
    (
        "NICE_HR_ANTICOAG",
        "High-Risk Medication: Anticoagulant Monitoring (APINCH)",
        "HIGH_RISK_DRUG",
        "High",
        "ATC_PREFIX",
        {"prefixes": ["B01AA", "B01AB", "B01AE", "B01AF"]},
        "Anticoagulants are top contributors to serious preventable medication harm; dosing errors in renal impairment or missed INR checks cause major bleeding or thrombosis.",
        "Verify indication, target INR (for VKAs) or recent CrCl/eGFR & body weight (for DOACs), bleeding signs, and patient anticoagulant alert card.",
    ),
    (
        "NICE_HR_HYPOGLYCEMIA",
        "High-Risk Medication: Insulin / Sulfonylurea Hypoglycemia",
        "HIGH_RISK_DRUG",
        "Moderate",
        "ATC_PREFIX",
        {"prefixes": ["A10A", "A10BB"]},
        "Insulins and sulfonylureas (especially long-acting agents like glibenclamide/glimepiride in elderly or CKD patients) carry significant risk of severe hypoglycemia and falls.",
        "Review HbA1c targets, renal function, recent hypoglycemic episodes, and meal-timing adherence; consider de-intensification in frail/elderly patients.",
    ),
    (
        "NICE_HR_OPIOIDS",
        "High-Risk Medication: Opioid Stewardship & Safety (APINCH)",
        "HIGH_RISK_DRUG",
        "High",
        "ATC_PREFIX",
        {"prefixes": ["N02A"]},
        "Chronic opioid therapy carries risks of dependence, tolerance, constipation, falls, and respiratory depression with limited long-term benefit in chronic non-cancer pain (NICE NG193 / NG5).",
        "Confirm acute vs chronic indication, review daily morphine-equivalent dose, co-prescribe laxative if chronic, and set a clear review/tapering plan.",
    ),
    (
        "NICE_HR_METHOTREXATE_IMMUNO",
        "High-Risk Medication: Methotrexate / Immunosuppressant Safety",
        "HIGH_RISK_DRUG",
        "High",
        "ATC_PREFIX",
        {"prefixes": ["L04AX03", "L01BA01", "L04AD", "L04AA"]},
        "Methotrexate and calcineurin/immunosuppressant agents have narrow safety margins; accidental daily dosing of weekly methotrexate can be fatal.",
        "Explicitly verify WEEKLY dosing day for non-oncology methotrexate, confirm folic acid supplementation, and review CBC, LFTs, and renal panel.",
    ),
    (
        "NICE_HR_NTI_CARDIAC_PSYCH",
        "High-Risk NTI Drug: Lithium / Digoxin / Amiodarone",
        "HIGH_RISK_DRUG",
        "High",
        "ATC_PREFIX",
        {"prefixes": ["N05AN", "C01AA", "C01BD"]},
        "Narrow Therapeutic Index (NTI) agents require routine therapeutic drug monitoring and organ-function surveillance to prevent severe cardiac, thyroid, pulmonary, or neurotoxicity.",
        "Check recent serum levels (lithium/digoxin), renal function, electrolytes (K+/Mg2+), and TFT/LFT/ECG as indicated.",
    ),
    (
        "NICE_HR_NSAID_SYSTEMIC",
        "High-Risk Medication: Systemic NSAID Renal/GI/CV Check",
        "HIGH_RISK_DRUG",
        "Moderate",
        "ATC_PREFIX",
        {"prefixes": ["M01A"]},
        "Systemic NSAIDs increase risks of GI bleeding, acute kidney injury, heart failure decompensation, and cardiovascular events (especially diclofenac and COX-2 inhibitors).",
        "Use the lowest effective dose for the shortest duration; evaluate GI risk factors (age 65+, prior ulcer) for PPI gastroprotection and monitor BP/eGFR.",
    ),

    # --- 5. DEPRESCRIBING & STEWARDSHIP REVIEWS (NICE NG5 / SMR) ---
    (
        "NICE_DEP_PPI",
        "PPI Stewardship & Long-Term Deprescribing Review",
        "DEPRESCRIBING",
        "Advisory",
        "ATC_PREFIX",
        {"prefixes": ["A02BC"]},
        "Proton pump inhibitors are frequently continued indefinitely without an ongoing indication, risking hypomagnesemia, B12 deficiency, C. difficile infection, and fractures.",
        "If not required for high-risk GI bleed prophylaxis, Barrett esophagus, or severe esophagitis, step down to lowest effective dose, PRN use, or trial cessation.",
    ),
    (
        "NICE_DEP_BENZO_ZDRUG",
        "Benzodiazepine / Z-Drug Dependence & Fall Review",
        "DEPRESCRIBING",
        "Moderate",
        "ATC_PREFIX",
        {"prefixes": ["N05BA", "N05CD", "N05CF"]},
        "Use of benzodiazepines or Z-drugs beyond 2-4 weeks leads to tolerance, dependence, cognitive impairment, and hip fractures in older adults.",
        "Avoid abrupt cessation if used long-term; discuss gradual structured tapering and non-pharmacological sleep/anxiety interventions.",
    ),
    (
        "NICE_DEP_STEROID",
        "Systemic Corticosteroid Duration & Tapering Review",
        "DEPRESCRIBING",
        "Moderate",
        "ATC_PREFIX",
        {"prefixes": ["H02AB"]},
        "Prolonged systemic corticosteroids carry risks of HPA-axis suppression, hyperglycemia, hypertension, osteoporosis, and infection.",
        "Confirm treatment duration, ensure gradual taper if used >3 weeks, monitor blood glucose/BP, and assess bone protection for chronic therapy.",
    ),
]


def main() -> None:
    with psycopg.connect(DEFAULT_DB_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM scientific_references WHERE ref_code = %s",
                (REF_CODE,),
            )
            if not cur.fetchone():
                raise RuntimeError(
                    f"Missing '{REF_CODE}' in scientific_references. Run importers/import_ich_m12_fda_ema.py first."
                )

            rows = [
                (
                    code,
                    name,
                    cat,
                    sev,
                    ttype,
                    json.dumps(tcfg),
                    rationale,
                    action,
                    REF_CODE,
                )
                for (code, name, cat, sev, ttype, tcfg, rationale, action) in NICE_NG5_RULES
            ]

            cur.executemany(
                """
                INSERT INTO nice_review_rules (
                    rule_code, rule_name, category, severity, trigger_type,
                    trigger_config, clinical_rationale, recommended_action, ref_code
                )
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s)
                ON CONFLICT (rule_code) DO UPDATE SET
                    rule_name          = EXCLUDED.rule_name,
                    category           = EXCLUDED.category,
                    severity           = EXCLUDED.severity,
                    trigger_type       = EXCLUDED.trigger_type,
                    trigger_config     = EXCLUDED.trigger_config,
                    clinical_rationale = EXCLUDED.clinical_rationale,
                    recommended_action = EXCLUDED.recommended_action,
                    ref_code           = EXCLUDED.ref_code
                """,
                rows,
            )

    print(f"NICE NG5 / SMR rules upserted : {len(NICE_NG5_RULES)}")


if __name__ == "__main__":
    main()