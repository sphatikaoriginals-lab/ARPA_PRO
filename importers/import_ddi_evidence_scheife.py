import os
import re
from dotenv import load_dotenv
import psycopg

load_dotenv()
DEFAULT_DB_URL = os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")
REF_CODE = "SCHEIFE_DDI_CDS_2015"

# Curated High-Evidence PK Overrides & Critical Pharmacodynamic (PD) DDI Pairs
CURATED_HIGH_EVIDENCE_DDIS = [
    # --- High-Evidence PK Upgrades ---
    (
        "Simvastatin", "Clarithromycin",
        "Victim: Simvastatin | Perpetrator: Clarithromycin",
        "CYP3A Inhibition", "Contraindicated", "High",
        "FDA/EMA Clinical DDI Study & Label Contraindication (ICH M12)",
        "Avoid",
        "Markedly elevated simvastatin exposure (>=5-fold AUC); high risk of rhabdomyolysis and acute kidney injury.",
        "Contraindicated. Suspend simvastatin during clarithromycin course or switch to azithromycin / non-CYP3A statin (rosuvastatin/pravastatin).",
    ),
    (
        "Simvastatin", "Itraconazole",
        "Victim: Simvastatin | Perpetrator: Itraconazole",
        "CYP3A Inhibition", "Contraindicated", "High",
        "FDA/EMA Clinical DDI Study & Label Contraindication (ICH M12)",
        "Avoid",
        "Extreme increase in simvastatin acid AUC (>10-fold); severe myopathy and rhabdomyolysis risk.",
        "Contraindicated. Hold simvastatin during systemic itraconazole therapy or switch statin.",
    ),
    (
        "Colchicine", "Clarithromycin",
        "Victim: Colchicine | Perpetrator: Clarithromycin",
        "CYP3A Inhibition", "Contraindicated", "High",
        "Clinical Toxicity Reports & FDA Label Warning (Dual CYP3A/P-gp)",
        "Avoid",
        "Fatal colchicine toxicity (pancytopenia, multiorgan failure), especially in renal or hepatic impairment.",
        "Avoid combination; strictly contraindicated in renal or hepatic impairment. Use alternative antibiotic (e.g., azithromycin if appropriate).",
    ),
    (
        "Tizanidine", "Ciprofloxacin",
        "Victim: Tizanidine | Perpetrator: Ciprofloxacin",
        "CYP1A2 Inhibition", "Contraindicated", "High",
        "Controlled Human PK Study (10-fold AUC increase; ICH M12 Index)",
        "Avoid",
        "~10-fold increase in tizanidine AUC causing severe hypotension, bradycardia, and excessive CNS sedation.",
        "Contraindicated. Choose an alternative antibiotic or alternative muscle relaxant.",
    ),
    (
        "Tizanidine", "Fluvoxamine",
        "Victim: Tizanidine | Perpetrator: Fluvoxamine",
        "CYP1A2 Inhibition", "Contraindicated", "High",
        "Controlled Human PK Study (>30-fold AUC increase; ICH M12 Index)",
        "Avoid",
        ">30-fold increase in tizanidine exposure leading to profound hypotension and somnolence.",
        "Contraindicated. Do not co-administer; select an alternative muscle relaxant.",
    ),
    (
        "Clopidogrel", "Omeprazole",
        "Victim: Clopidogrel (Prodrug) | Perpetrator: Omeprazole",
        "CYP2C19 Inhibition", "Major", "High",
        "FDA/EMA Clinical PD/PK Studies & Boxed/Label Guidance",
        "Avoid",
        "Reduced conversion of clopidogrel to its active antiplatelet thiol metabolite, increasing thrombotic/stent event risk.",
        "Avoid co-administration. Replace omeprazole with pantoprazole or rabeprazole (minimal CYP2C19 inhibition).",
    ),
    (
        "Clopidogrel", "Esomeprazole",
        "Victim: Clopidogrel (Prodrug) | Perpetrator: Esomeprazole",
        "CYP2C19 Inhibition", "Major", "High",
        "FDA/EMA Clinical PD/PK Studies & Regulatory Label Guidance",
        "Avoid",
        "Impaired CYP2C19 bioactivation of clopidogrel resulting in reduced platelet inhibition.",
        "Avoid co-administration. Switch PPI to pantoprazole.",
    ),
    (
        "Digoxin", "Amiodarone",
        "Victim: Digoxin (NTI) | Perpetrator: Amiodarone",
        "P-gp Inhibition", "Major", "High",
        "Controlled Clinical Studies & ICH M12 Transporter Evidence",
        "Adjust Dose",
        "~70-100% increase in serum digoxin concentration risking arrhythmias, nausea, and visual disturbances.",
        "Reduce digoxin dose by 50% upon starting amiodarone and monitor serum digoxin levels and ECG closely.",
    ),
    (
        "Warfarin", "Fluconazole",
        "Victim: Warfarin (NTI) | Perpetrator: Fluconazole",
        "CYP2C9 Inhibition", "Major", "High",
        "Controlled Clinical Studies & ICH M12 CYP2C9 Index Evidence",
        "Adjust Dose",
        "Markedly increased S-warfarin exposure and INR elevation with high risk of serious hemorrhage.",
        "Empirically reduce warfarin dose by 25-50% or monitor INR within 2-3 days and adjust accordingly.",
    ),
    (
        "Warfarin", "Amiodarone",
        "Victim: Warfarin (NTI) | Perpetrator: Amiodarone",
        "CYP2C9 Inhibition", "Major", "High",
        "Controlled Clinical Studies & Long-Half-Life Regulatory Warning",
        "Adjust Dose",
        "Pronounced, delayed increase in INR and major bleeding risk persisting weeks after amiodarone changes.",
        "Reduce warfarin dose by 30-50% when initiating amiodarone and monitor INR weekly for at least 6-8 weeks.",
    ),
    (
        "Repaglinide", "Gemfibrozil",
        "Victim: Repaglinide | Perpetrator: Gemfibrozil",
        "CYP2C8 Inhibition", "Contraindicated", "High",
        "Controlled Human PK Study (~8-fold AUC increase; ICH M12 Index)",
        "Avoid",
        "~8-fold increase in repaglinide exposure causing severe, prolonged hypoglycemia.",
        "Contraindicated. Use fenofibrate instead of gemfibrozil or switch antidiabetic agent.",
    ),
    (
        "Repaglinide", "Clopidogrel",
        "Victim: Repaglinide | Perpetrator: Clopidogrel",
        "CYP2C8 Inhibition", "Major", "High",
        "Controlled Human PK Study (4-5-fold AUC increase; ICH M12)",
        "Avoid",
        "4- to 5-fold increase in repaglinide AUC via clopidogrel glucuronide metabolite, risking severe hypoglycemia.",
        "Avoid combination if possible; if unavoidable, start repaglinide at 0.5 mg before meals (max 4 mg/day) and monitor glucose.",
    ),
    (
        "Metformin", "Dolutegravir",
        "Victim: Metformin | Perpetrator: Dolutegravir",
        "OCT2/MATE1 Inhibition", "Moderate", "High",
        "Controlled Clinical PK Study (ICH M12 OCT2/MATE1 Index)",
        "Adjust Dose",
        "Increased metformin plasma AUC (up to ~80-145%) raising GI intolerance and lactic acidosis risk in renal decline.",
        "Limit total daily metformin dose to 1000 mg/day when starting or adjusting dolutegravir; monitor renal function.",
    ),
    (
        "Tamoxifen", "Fluoxetine",
        "Victim: Tamoxifen (Prodrug) | Perpetrator: Fluoxetine",
        "CYP2D6 Inhibition", "Major", "High",
        "Clinical Oncology Pharmacogenomic & PK Evidence (EMA/FDA)",
        "Avoid",
        "Strong CYP2D6 inhibition blocks conversion of tamoxifen to active endoxifen, increasing breast cancer recurrence risk.",
        "Avoid strong CYP2D6 inhibitors. Switch antidepressant to venlafaxine, desvenlafaxine, or citalopram/escitalopram.",
    ),
    (
        "Tamoxifen", "Paroxetine",
        "Victim: Tamoxifen (Prodrug) | Perpetrator: Paroxetine",
        "CYP2D6 Inhibition", "Major", "High",
        "Clinical Oncology Outcomes & PK Studies (EMA/FDA)",
        "Avoid",
        "Substantial drop in active endoxifen levels linked to reduced tamoxifen efficacy.",
        "Avoid co-administration. Use a weak/non-CYP2D6-inhibiting antidepressant (e.g., venlafaxine or escitalopram).",
    ),
    (
        "Methotrexate", "Probenecid",
        "Victim: Methotrexate (NTI) | Perpetrator: Probenecid",
        "OAT3 Inhibition", "Major", "High",
        "Controlled Clinical PK Study (ICH M12 OAT3 Index)",
        "Avoid",
        "2- to 4-fold increase in methotrexate levels due to blocked renal tubular secretion; severe myelosuppression risk.",
        "Avoid combination; if clinically essential, dramatically reduce methotrexate dose and monitor CBC and renal function closely.",
    ),

    # --- Critical Pharmacodynamic (PD) & Non-CYP Clinical DDI Pairs ---
    (
        "Sildenafil", "Glyceryl trinitrate",
        "Mutual Pharmacodynamic Synergy",
        "PD Vasodilation / Severe Hypotension", "Contraindicated", "High",
        "Randomized Clinical Trials & Global Regulatory Boxed Warning",
        "Avoid",
        "Synergistic cGMP accumulation causing life-threatening hypotension, syncope, and myocardial ischemia.",
        "Strictly contraindicated. Do not administer nitrates within 24 hours of sildenafil (48 hours for tadalafil).",
    ),
    (
        "Sildenafil", "Isosorbide mononitrate",
        "Mutual Pharmacodynamic Synergy",
        "PD Vasodilation / Severe Hypotension", "Contraindicated", "High",
        "Randomized Clinical Trials & Global Regulatory Boxed Warning",
        "Avoid",
        "Profound refractory hypotension due to additive nitric oxide / cGMP vasodilation.",
        "Strictly contraindicated in patients taking regular or intermittent organic nitrates.",
    ),
    (
        "Sildenafil", "Isosorbide dinitrate",
        "Mutual Pharmacodynamic Synergy",
        "PD Vasodilation / Severe Hypotension", "Contraindicated", "High",
        "Randomized Clinical Trials & Global Regulatory Boxed Warning",
        "Avoid",
        "Profound refractory hypotension due to additive nitric oxide / cGMP vasodilation.",
        "Strictly contraindicated. Use non-nitrate antianginal therapy or avoid PDE5 inhibitors.",
    ),
    (
        "Tadalafil", "Glyceryl trinitrate",
        "Mutual Pharmacodynamic Synergy",
        "PD Vasodilation / Severe Hypotension", "Contraindicated", "High",
        "Randomized Clinical Trials & Global Regulatory Boxed Warning",
        "Avoid",
        "Prolonged, life-threatening hypotension (tadalafil half-life ~17.5 hours).",
        "Strictly contraindicated. Wait at least 48 hours after tadalafil before any nitrate administration.",
    ),
    (
        "Tadalafil", "Isosorbide mononitrate",
        "Mutual Pharmacodynamic Synergy",
        "PD Vasodilation / Severe Hypotension", "Contraindicated", "High",
        "Randomized Clinical Trials & Global Regulatory Boxed Warning",
        "Avoid",
        "Prolonged, severe systemic hypotension and risk of cardiovascular collapse.",
        "Strictly contraindicated.",
    ),
    (
        "Warfarin", "Acetylsalicylic acid",
        "Victim: Warfarin | Additive Antiplatelet Effect",
        "PD Anticoagulant + Antiplatelet Bleeding", "Major", "High",
        "Large Randomized Trials & Systematic Reviews",
        "Monitor Closely",
        "Substantially increased risk of major gastrointestinal and intracranial bleeding.",
        "Avoid unless a specific high-risk indication exists (e.g., mechanical valve/recent ACS). Keep aspirin <=75-100 mg/day, add PPI gastroprotection, and monitor INR/bleeding.",
    ),
    (
        "Warfarin", "Ibuprofen",
        "Victim: Warfarin | Additive GI & Platelet Risk",
        "PD Anticoagulant + NSAID Bleeding", "Major", "High",
        "Observational Cohort Studies & Regulatory Warnings",
        "Avoid",
        "Elevated risk of severe GI hemorrhage via gastric mucosal injury, platelet inhibition, and CYP2C9 competition.",
        "Avoid systemic NSAIDs in patients on warfarin. Prefer paracetamol (monitoring INR if >2 g/day) or topical therapy.",
    ),
    (
        "Warfarin", "Diclofenac",
        "Victim: Warfarin | Additive GI & Platelet Risk",
        "PD Anticoagulant + NSAID Bleeding", "Major", "High",
        "Observational Cohort Studies & Regulatory Warnings",
        "Avoid",
        "High risk of serious gastrointestinal bleeding and INR instability.",
        "Avoid combination. If unavoidable, use shortest duration with mandatory PPI gastroprotection and frequent INR checks.",
    ),
    (
        "Warfarin", "Aceclofenac",
        "Victim: Warfarin | Additive GI & Platelet Risk",
        "PD Anticoagulant + NSAID Bleeding", "Major", "High",
        "NSAID Class Clinical Evidence & Regulatory Guidance",
        "Avoid",
        "Increased risk of major GI bleeding and enhanced anticoagulant effect.",
        "Avoid combination; consider paracetamol or non-NSAID analgesics and add PPI if NSAID is essential.",
    ),
    (
        "Telmisartan", "Spironolactone",
        "Mutual Renal Potassium Retention",
        "PD RAAS + Potassium-Sparing Hyperkalemia", "Major", "High",
        "Clinical Trials & NICE/Cardiology Guidelines",
        "Monitor Closely",
        "Additive aldosterone suppression causing potentially fatal hyperkalemia and worsening renal function.",
        "Avoid routine combination unless indicated for heart failure/resistant hypertension; monitor serum potassium and eGFR within 1-2 weeks.",
    ),
    (
        "Losartan", "Spironolactone",
        "Mutual Renal Potassium Retention",
        "PD RAAS + Potassium-Sparing Hyperkalemia", "Major", "High",
        "Clinical Trials & NICE/Cardiology Guidelines",
        "Monitor Closely",
        "High risk of severe hyperkalemia, particularly in CKD, diabetes, or elderly patients.",
        "Check baseline and follow-up serum potassium and creatinine within 7-14 days; avoid potassium supplements.",
    ),
    (
        "Ramipril", "Spironolactone",
        "Mutual Renal Potassium Retention",
        "PD RAAS + Potassium-Sparing Hyperkalemia", "Major", "High",
        "RALES Trial Post-Marketing Data & NICE Guidelines",
        "Monitor Closely",
        "Life-threatening hyperkalemia and acute kidney injury risk.",
        "Keep spironolactone <=25 mg/day when combined for HFrEF; monitor serum K+ and renal function closely.",
    ),
    (
        "Enalapril", "Spironolactone",
        "Mutual Renal Potassium Retention",
        "PD RAAS + Potassium-Sparing Hyperkalemia", "Major", "High",
        "Clinical Trials & NICE/Cardiology Guidelines",
        "Monitor Closely",
        "Increased risk of severe hyperkalemia and renal impairment.",
        "Monitor serum potassium and creatinine closely; avoid potassium supplements and NSAIDs.",
    ),
    (
        "Linezolid", "Escitalopram",
        "Mutual Serotonergic Excess",
        "PD Serotonin Syndrome (MAOI + SSRI)", "Contraindicated", "High",
        "FDA Safety Communication & Clinical Case Series",
        "Avoid",
        "Linezolid is a reversible non-selective MAO inhibitor; co-administration with SSRIs can precipitate life-threatening serotonin syndrome.",
        "Avoid combination. Choose an alternative antibiotic (e.g., vancomycin/daptomycin) or stop SSRI with washout if non-urgent.",
    ),
    (
        "Linezolid", "Sertraline",
        "Mutual Serotonergic Excess",
        "PD Serotonin Syndrome (MAOI + SSRI)", "Contraindicated", "High",
        "FDA Safety Communication & Clinical Case Series",
        "Avoid",
        "High risk of severe serotonin toxicity (hyperthermia, clonus, autonomic instability).",
        "Avoid combination; use an alternative antibiotic unless life-threatening infection leaves no option (monitor closely in hospital).",
    ),
    (
        "Linezolid", "Fluoxetine",
        "Mutual Serotonergic Excess",
        "PD Serotonin Syndrome (MAOI + SSRI)", "Contraindicated", "High",
        "FDA Safety Communication & Clinical Case Series",
        "Avoid",
        "Prolonged risk of serotonin syndrome due to fluoxetine/norfluoxetine 5-week washout window.",
        "Contraindicated. Select a non-MAOI antibiotic.",
    ),
    (
        "Tramadol", "Escitalopram",
        "Mutual Serotonergic & Seizure Threshold Risk",
        "PD Serotonin Syndrome / Seizure Risk", "Major", "Moderate",
        "Pharmacovigilance & Clinical Case Reports (DIPS)",
        "Monitor Closely",
        "Additive serotonergic activity and lowered seizure threshold.",
        "Consider a non-serotonergic analgesic; if combined, use lowest tramadol dose and counsel on agitation, tremor, diaphoresis, or fever.",
    ),
    (
        "Tramadol", "Sertraline",
        "Mutual Serotonergic & Seizure Threshold Risk",
        "PD Serotonin Syndrome / Seizure Risk", "Major", "Moderate",
        "Pharmacovigilance & Clinical Case Reports (DIPS)",
        "Monitor Closely",
        "Increased risk of serotonin toxicity and seizures.",
        "Prefer alternative analgesic; if used together, start low and monitor for serotonergic symptoms.",
    ),
    (
        "Amiodarone", "Levofloxacin",
        "Mutual Cardiac Repolarization Delay",
        "PD Additive QT Prolongation", "Major", "High",
        "CredibleMeds Known-Risk QT Drug Evidence & Regulatory Labels",
        "Avoid",
        "Additive QTc prolongation carrying high risk of Torsades de Pointes ventricular arrhythmia.",
        "Avoid fluoroquinolone if a non-QT-prolonging antibiotic is available; otherwise obtain baseline/follow-up ECG and correct K+/Mg2+.",
    ),
    (
        "Amiodarone", "Azithromycin",
        "Mutual Cardiac Repolarization Delay",
        "PD Additive QT Prolongation", "Major", "High",
        "CredibleMeds Known-Risk QT Drug Evidence & FDA Warning",
        "Avoid",
        "Increased risk of QTc prolongation and Torsades de Pointes.",
        "Avoid combination where possible; monitor QTc and electrolytes (K+, Mg2+) if essential.",
    ),
    (
        "Amiodarone", "Ondansetron",
        "Mutual Cardiac Repolarization Delay",
        "PD Additive QT Prolongation", "Major", "Moderate",
        "CredibleMeds Known-Risk QT Drug Evidence & Label Guidance",
        "Monitor Closely",
        "Additive QTc prolongation especially with high-dose IV ondansetron or hypokalemia.",
        "Use lowest effective ondansetron dose or consider non-QT antiemetic; monitor ECG and electrolytes.",
    ),
    (
        "Methotrexate", "Ibuprofen",
        "Victim: Methotrexate (NTI) | Reduced Renal Clearance",
        "PD/PK NSAID + Methotrexate Toxicity", "Major", "High",
        "Clinical Toxicity Reports & Rheumatology Guidelines",
        "Avoid",
        "NSAIDs reduce renal perfusion and inhibit OAT-mediated methotrexate excretion, risking severe bone marrow suppression and mucositis.",
        "Strictly avoid with high-dose methotrexate; with low-dose weekly rheumatologic methotrexate, avoid OTC NSAIDs or monitor CBC/renal function closely.",
    ),
    (
        "Methotrexate", "Diclofenac",
        "Victim: Methotrexate (NTI) | Reduced Renal Clearance",
        "PD/PK NSAID + Methotrexate Toxicity", "Major", "High",
        "Clinical Toxicity Reports & Rheumatology Guidelines",
        "Avoid",
        "Impaired renal elimination of methotrexate leading to severe hematologic, hepatic, or GI toxicity.",
        "Avoid co-administration with high-dose methotrexate; monitor CBC and creatinine closely if low-dose methotrexate is co-prescribed.",
    ),
    (
        "Lithium", "Ibuprofen",
        "Victim: Lithium (NTI) | Reduced Renal Clearance",
        "PK/PD NSAID + Lithium Toxicity", "Major", "High",
        "Controlled Clinical Studies & Psychiatry Guidelines",
        "Monitor Closely",
        "NSAIDs decrease renal lithium clearance by 15-60%, risking tremor, ataxia, confusion, and renal toxicity.",
        "Avoid NSAIDs when possible (prefer paracetamol); if required, check serum lithium within 5 days and reduce dose.",
    ),
    (
        "Lithium", "Diclofenac",
        "Victim: Lithium (NTI) | Reduced Renal Clearance",
        "PK/PD NSAID + Lithium Toxicity", "Major", "High",
        "Controlled Clinical Studies & Psychiatry Guidelines",
        "Monitor Closely",
        "Significant elevation of serum lithium concentration with narrow-therapeutic-index neurotoxicity risk.",
        "Avoid combination or reduce lithium dose preemptively with serum level monitoring within 4-5 days.",
    ),
    (
        "Ciprofloxacin", "Calcium",
        "Victim: Ciprofloxacin | GI Chelation",
        "PK GI Absorption Chelation", "Moderate", "High",
        "Controlled Human Bioavailability Studies",
        "Separate Timing",
        "Polyvalent cations chelate fluoroquinolones in the GI tract, reducing antibiotic absorption by 30-50% (treatment failure).",
        "Administer ciprofloxacin at least 2 hours before or 6 hours after calcium/iron/magnesium/aluminum supplements or antacids.",
    ),
    (
        "Levothyroxine sodium", "Calcium",
        "Victim: Levothyroxine | GI Binding",
        "PK GI Absorption Binding", "Moderate", "High",
        "Controlled Clinical Absorption Studies & Endocrine Guidelines",
        "Separate Timing",
        "Calcium salts bind levothyroxine in the gut, lowering absorption and elevating TSH.",
        "Separate administration by at least 4 hours (take levothyroxine on an empty stomach 30-60 min before breakfast).",
    ),
]

NAME_ALIASES = {
    "acetylsalicylic acid": ["acetylsalicylic acid", "aspirin"],
    "glyceryl trinitrate": ["glyceryl trinitrate", "nitroglycerin"],
    "levothyroxine sodium": ["levothyroxine sodium", "levothyroxine"],
    "ciclosporin": ["ciclosporin", "cyclosporine"],
    "calcium": ["calcium carbonate", "calcium", "calcium citrate"],
    "lithium": ["lithium", "lithium carbonate"],
}


def resolve_ing(name: str, existing: dict[str, str]) -> str | None:
    k = re.sub(r"\s+", " ", name.strip().lower())
    candidates = NAME_ALIASES.get(k, [k])
    for cand in candidates:
        if cand in existing:
            return existing[cand]
    for cand in candidates:
        for ex_name, ex_id in existing.items():
            if ex_name.startswith(cand + " "):
                return ex_id
    return None


def canonical_pair(id1: str, id2: str) -> tuple[str, str]:
    return (id1, id2) if id1 < id2 else (id2, id1)


def pathways_match(sub_pathway: str, perp_pathway: str) -> bool:
    if sub_pathway == perp_pathway:
        return True
    if {sub_pathway, perp_pathway} == {"OAT1/OAT3", "OAT3"}:
        return True
    return False


def grade_mechanistic_pair(sub: dict, perp: dict) -> dict | None:
    ptype = sub["pathway_type"]
    pathway = perp["pathway_name"]
    s_pot = sub["potency_or_class"]
    p_pot = perp["potency_or_class"]
    p_role = perp["role"]
    s_nti = sub["is_nti"]
    both_index = sub["is_regulatory_index"] and perp["is_regulatory_index"]
    any_index = sub["is_regulatory_index"] or perp["is_regulatory_index"]

    sub_name = sub["generic_name"]
    perp_name = perp["generic_name"]

    if p_pot == "weak" and not s_nti:
        return None

    if ptype == "CYP":
        if p_role == "inhibitor":
            if s_pot == "prodrug":
                severity = "Major" if p_pot in ("strong", "moderate") else "Moderate"
                actionability = "Avoid" if p_pot == "strong" else "Monitor Closely"
                effect = f"{perp_name} ({p_pot} {pathway} inhibitor) blocks bioactivation of prodrug {sub_name}, risking therapeutic failure."
                mgmt = f"Avoid co-administration or switch to an alternative agent not dependent on {pathway} activation."
            elif p_pot == "strong" and (s_pot == "sensitive" or s_nti):
                severity = "Major"
                actionability = "Avoid" if s_nti else "Adjust Dose"
                effect = f"{perp_name} (strong {pathway} inhibitor, AUC >=5x) markedly raises {sub_name} plasma exposure; high toxicity risk."
                mgmt = f"Avoid combination if alternatives exist; otherwise reduce {sub_name} dose and monitor closely for toxicity."
            elif p_pot == "strong" and s_pot == "moderate_sensitive":
                severity = "Major"
                actionability = "Adjust Dose"
                effect = f"{perp_name} (strong {pathway} inhibitor) increases {sub_name} exposure (typically 2x-<5x)."
                mgmt = f"Consider dose reduction of {sub_name} and monitor for concentration-dependent adverse effects."
            elif p_pot == "moderate" and (s_pot == "sensitive" or s_nti):
                severity = "Major" if s_nti else "Moderate"
                actionability = "Adjust Dose" if s_nti else "Monitor Closely"
                effect = f"{perp_name} (moderate {pathway} inhibitor, AUC 2x-<5x) elevates exposure of {'NTI ' if s_nti else ''}{sub_name}."
                mgmt = f"Monitor clinical response/levels closely and adjust {sub_name} dose as needed."
            else:
                severity = "Moderate"
                actionability = "Monitor Closely"
                effect = f"{perp_name} ({p_pot} {pathway} inhibitor) may moderately raise {sub_name} exposure."
                mgmt = f"Monitor patient for enhanced {sub_name} adverse effects; adjust dose if symptoms occur."
        else:
            if p_pot == "strong" and (s_pot == "sensitive" or s_nti):
                severity = "Major"
                actionability = "Avoid"
                effect = f"{perp_name} (strong {pathway} inducer, AUC decrease >=80%) severely reduces {sub_name} levels, risking treatment failure."
                mgmt = f"Avoid combination; if unavoidable, monitor therapeutic effect/levels closely and consider dose escalation (with tapering on withdrawal)."
            elif p_pot == "strong":
                severity = "Major"
                actionability = "Adjust Dose"
                effect = f"{perp_name} (strong {pathway} inducer) substantially lowers {sub_name} plasma concentration."
                mgmt = f"Monitor for loss of {sub_name} efficacy and adjust dose or select a non-inducing alternative."
            else:
                severity = "Moderate"
                actionability = "Monitor Closely"
                effect = f"{perp_name} ({p_pot} {pathway} inducer) may decrease {sub_name} exposure by 50-<80%."
                mgmt = f"Monitor for reduced clinical efficacy of {sub_name} and adjust therapy if needed."
    else:
        if p_role == "inhibitor":
            severity = "Major" if s_nti else "Moderate"
            actionability = "Adjust Dose" if s_nti else "Monitor Closely"
            effect = f"{perp_name} (clinical {pathway} inhibitor) increases systemic exposure of {'NTI ' if s_nti else ''}{sub_name}."
            mgmt = f"{'Reduce dose or monitor drug levels closely for ' + sub_name + ' toxicity.' if s_nti else 'Monitor for enhanced ' + sub_name + ' toxicity (e.g., myopathy/bleeding/hypotension) and cap dose if needed.'}"
        else:
            severity = "Major" if s_nti else "Moderate"
            actionability = "Avoid" if s_nti else "Monitor Closely"
            effect = f"{perp_name} (clinical {pathway} inducer) lowers systemic exposure of {'NTI ' if s_nti else ''}{sub_name}, risking therapeutic failure."
            mgmt = f"Avoid combination or monitor closely for loss of {sub_name} efficacy."

    if both_index:
        evidence_grade = "High"
        evidence_basis = "ICH M12 Regulatory Clinical Index Pair (FDA/EMA 2024)"
    elif any_index or s_nti:
        evidence_grade = "Moderate"
        evidence_basis = "ICH M12 Mechanistic Extrapolation (Index/NTI Substrate)"
    else:
        evidence_grade = "Theoretical"
        evidence_basis = "Mechanistic Pathway Class Extrapolation (Scheife DRIVE)"

    action_noun = "Inhibition" if p_role == "inhibitor" else "Induction"
    return {
        "object_role": f"Victim: {sub_name} | Perpetrator: {perp_name}",
        "pathway_or_class": f"{pathway} {action_noun}",
        "severity": severity,
        "evidence_grade": evidence_grade,
        "evidence_basis": evidence_basis,
        "actionability": actionability,
        "expected_effect": effect,
        "clinical_management": mgmt,
    }


def main() -> None:
    with psycopg.connect(DEFAULT_DB_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    m.ingredient_id,
                    i.generic_name::text,
                    m.pathway_type,
                    m.pathway_name,
                    m.role,
                    m.potency_or_class,
                    m.is_regulatory_index,
                    m.is_nti
                FROM ingredient_pk_mechanisms m
                JOIN ingredients i ON i.ingredient_id = m.ingredient_id
                """
            )
            mechs = [
                {
                    "ingredient_id": r[0],
                    "generic_name": r[1],
                    "pathway_type": r[2],
                    "pathway_name": r[3],
                    "role": r[4],
                    "potency_or_class": r[5],
                    "is_regulatory_index": bool(r[6]),
                    "is_nti": bool(r[7]),
                }
                for r in cur.fetchall()
            ]

            substrates = [m for m in mechs if m["role"] == "substrate"]
            perpetrators = [m for m in mechs if m["role"] in ("inhibitor", "inducer")]

            rules_map: dict[tuple[str, str, str], tuple] = {}
            mech_count = 0

            for sub in substrates:
                for perp in perpetrators:
                    if sub["ingredient_id"] == perp["ingredient_id"]:
                        continue
                    if not pathways_match(sub["pathway_name"], perp["pathway_name"]):
                        continue
                    graded = grade_mechanistic_pair(sub, perp)
                    if not graded:
                        continue

                    a_id, b_id = canonical_pair(sub["ingredient_id"], perp["ingredient_id"])
                    key = (a_id, b_id, graded["pathway_or_class"])
                    rules_map[key] = (
                        a_id,
                        b_id,
                        graded["object_role"],
                        graded["pathway_or_class"],
                        graded["severity"],
                        graded["evidence_grade"],
                        graded["evidence_basis"],
                        graded["actionability"],
                        graded["expected_effect"],
                        graded["clinical_management"],
                        REF_CODE,
                    )
                    mech_count += 1

            cur.execute("SELECT LOWER(generic_name::text), ingredient_id FROM ingredients")
            existing_ing = dict(cur.fetchall())

            curated_loaded = 0
            curated_unmatched = []

            for (
                drug_a, drug_b, obj_role, pathway_cls, severity,
                ev_grade, ev_basis, action, effect, mgmt
            ) in CURATED_HIGH_EVIDENCE_DDIS:
                id_a = resolve_ing(drug_a, existing_ing)
                id_b = resolve_ing(drug_b, existing_ing)
                if not id_a or not id_b:
                    if not id_a:
                        curated_unmatched.append(drug_a)
                    if not id_b:
                        curated_unmatched.append(drug_b)
                    continue

                a_id, b_id = canonical_pair(id_a, id_b)
                key = (a_id, b_id, pathway_cls)
                rules_map[key] = (
                    a_id, b_id, obj_role, pathway_cls, severity,
                    ev_grade, ev_basis, action, effect, mgmt, REF_CODE
                )
                curated_loaded += 1

            cur.executemany(
                """
                INSERT INTO ddi_evidence_rules (
                    ingredient_a_id, ingredient_b_id, object_role, pathway_or_class,
                    severity, evidence_grade, evidence_basis, actionability,
                    expected_effect, clinical_management, ref_code
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (ingredient_a_id, ingredient_b_id, pathway_or_class) DO UPDATE SET
                    object_role         = EXCLUDED.object_role,
                    severity            = EXCLUDED.severity,
                    evidence_grade      = EXCLUDED.evidence_grade,
                    evidence_basis      = EXCLUDED.evidence_basis,
                    actionability       = EXCLUDED.actionability,
                    expected_effect     = EXCLUDED.expected_effect,
                    clinical_management = EXCLUDED.clinical_management,
                    ref_code            = EXCLUDED.ref_code
                """,
                list(rules_map.values()),
            )

    print(f"Mechanistic PK pairs evaluated  : {mech_count:,}")
    print(f"Curated High-Evidence PK/PD     : {curated_loaded:,}")
    print(f"Total unique DDI rules upserted : {len(rules_map):,}")
    if curated_unmatched:
        print(f"Unmatched curated ingredients   : {sorted(set(curated_unmatched))}")


if __name__ == "__main__":
    main()