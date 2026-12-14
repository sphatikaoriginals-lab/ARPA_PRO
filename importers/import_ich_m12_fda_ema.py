import os
import re
from dotenv import load_dotenv
import psycopg

load_dotenv()
DEFAULT_DB_URL = os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")

SCIENTIFIC_REFERENCES = [
    (
        "FDA_ICH_M12_2024",
        "M12 Drug Interaction Studies — Guidance for Industry",
        "U.S. Food and Drug Administration (FDA) / ICH",
        2024,
        "PK_REGULATORY",
        "FDA / ICH Harmonised Guideline M12: Drug Interaction Studies (ICH Step 4 May 2024; FDA Final Guidance Aug 2024).",
        "https://www.fda.gov/regulatory-information/search-fda-guidance-documents/m12-drug-interaction-studies",
    ),
    (
        "EMA_ICH_M12_2024",
        "ICH M12 Guideline on Drug Interaction Studies",
        "European Medicines Agency (EMA) / ICH",
        2024,
        "PK_REGULATORY",
        "EMA / CHMP ICH M12 Guideline on Drug Interaction Studies (EMA/CHMP/ICH/652460/2022, adopted 2024).",
        "https://www.ema.europa.eu/en/ich-m12-drug-interaction-studies-scientific-guideline",
    ),
    (
        "EMA_DDI_2012",
        "Guideline on the Investigation of Drug Interactions",
        "European Medicines Agency (EMA)",
        2012,
        "PK_REGULATORY",
        "EMA Committee for Human Medicinal Products (CHMP): Guideline on the Investigation of Drug Interactions (CPMP/EWP/560/95/Rev. 1 Corr. 2).",
        "https://www.ema.europa.eu/en/investigation-drug-interactions-scientific-guideline",
    ),
    (
        "NICE_NG5_SMR",
        "Medicines Optimisation: The Safe and Effective Use of Medicines & Structured Medication Review",
        "National Institute for Health and Care Excellence (NICE)",
        2015,
        "CLINICAL_REVIEW",
        "NICE Guideline [NG5]: Medicines optimisation — the safe and effective use of medicines to enable the best possible outcomes (and NHS/NICE Structured Medication Review standards).",
        "https://www.nice.org.uk/guidance/ng5",
    ),
    (
        "SCHEIFE_DDI_CDS_2015",
        "Consensus Recommendations for Systematic Evaluation of Drug-Drug Interaction Evidence for Clinical Decision Support",
        "Drug Safety / DDI CDS Consensus Panel (Scheife et al.)",
        2015,
        "EVIDENCE_GRADING",
        "Scheife RT, Hines LE, Boyce RD, et al. Consensus recommendations for systematic evaluation of drug-drug interaction evidence for clinical decision support. Drug Saf. 2015;38(2):197-206. doi:10.1007/s40264-014-0262-8.",
        "https://pubmed.ncbi.nlm.nih.gov/25556085/",
    ),
]

# Tuple format:
# (ingredient_name, pathway_type, pathway_name, role, potency_or_class, auc_change_band, is_index, is_nti, clinical_note, ref_code)
ICH_M12_MECHANISMS = [
    # --- CYP3A (CYP3A4/5) ---
    ("Midazolam", "CYP", "CYP3A", "substrate", "sensitive", ">=5x with strong inhibitor", True, False, "Primary FDA/EMA ICH M12 clinical index substrate for CYP3A.", "FDA_ICH_M12_2024"),
    ("Triazolam", "CYP", "CYP3A", "substrate", "sensitive", ">=5x with strong inhibitor", True, False, "FDA/EMA ICH M12 sensitive index substrate for CYP3A.", "FDA_ICH_M12_2024"),
    ("Simvastatin", "CYP", "CYP3A", "substrate", "sensitive", ">=5x with strong inhibitor", False, False, "High myopathy/rhabdomyolysis risk with strong CYP3A inhibitors.", "EMA_ICH_M12_2024"),
    ("Lovastatin", "CYP", "CYP3A", "substrate", "sensitive", ">=5x with strong inhibitor", False, False, "High myopathy/rhabdomyolysis risk with strong CYP3A inhibitors.", "EMA_ICH_M12_2024"),
    ("Atorvastatin", "CYP", "CYP3A", "substrate", "moderate_sensitive", "2x-<5x with strong inhibitor", False, False, "Moderately sensitive CYP3A substrate; monitor for myopathy or cap dose.", "FDA_ICH_M12_2024"),
    ("Quetiapine", "CYP", "CYP3A", "substrate", "sensitive", ">=5x with strong inhibitor", False, False, "Avoid strong CYP3A inhibitors; QT/sedation toxicity risk.", "FDA_ICH_M12_2024"),
    ("Sildenafil", "CYP", "CYP3A", "substrate", "sensitive", ">=5x with strong inhibitor", False, False, "Markedly increased exposure and hypotension risk with strong CYP3A inhibitors.", "FDA_ICH_M12_2024"),
    ("Tacrolimus", "CYP", "CYP3A", "substrate", "sensitive", ">=5x with strong inhibitor", False, True, "Narrow therapeutic index immunosuppressant; monitor trough levels closely.", "EMA_DDI_2012"),
    ("Colchicine", "CYP", "CYP3A", "substrate", "sensitive", "2x-<5x+", False, True, "NTI drug; fatal toxicity reported with strong CYP3A + P-gp inhibitors.", "FDA_ICH_M12_2024"),
    ("Alprazolam", "CYP", "CYP3A", "substrate", "moderate_sensitive", "2x-<5x with strong inhibitor", False, False, "Excessive CNS depression with strong CYP3A inhibitors.", "FDA_ICH_M12_2024"),
    ("Amlodipine", "CYP", "CYP3A", "substrate", "moderate_sensitive", "1.25x-<2x+", False, False, "Monitor BP/edema with strong CYP3A inhibitors (e.g., clarithromycin).", "EMA_ICH_M12_2024"),
    ("Rivaroxaban", "CYP", "CYP3A", "substrate", "moderate_sensitive", "2x-<5x with dual CYP3A/P-gp inhibitor", False, True, "Dual CYP3A4 + P-gp substrate; major bleeding risk with combined strong inhibitors.", "EMA_ICH_M12_2024"),
    ("Apixaban", "CYP", "CYP3A", "substrate", "moderate_sensitive", "2x-<5x with dual CYP3A/P-gp inhibitor", False, True, "Dual CYP3A4 + P-gp substrate; reduce dose or avoid with combined strong inhibitors.", "EMA_ICH_M12_2024"),
    ("Clarithromycin", "CYP", "CYP3A", "inhibitor", "strong", ">=5x", True, False, "FDA/EMA ICH M12 strong index inhibitor of CYP3A.", "FDA_ICH_M12_2024"),
    ("Itraconazole", "CYP", "CYP3A", "inhibitor", "strong", ">=5x", True, False, "FDA/EMA ICH M12 strong index inhibitor of CYP3A.", "FDA_ICH_M12_2024"),
    ("Ketoconazole", "CYP", "CYP3A", "inhibitor", "strong", ">=5x", False, False, "Classic strong CYP3A inhibitor (systemic use restricted due to hepatotoxicity).", "EMA_DDI_2012"),
    ("Voriconazole", "CYP", "CYP3A", "inhibitor", "strong", ">=5x", False, False, "Strong clinical CYP3A inhibitor.", "FDA_ICH_M12_2024"),
    ("Posaconazole", "CYP", "CYP3A", "inhibitor", "strong", ">=5x", False, False, "Strong clinical CYP3A inhibitor.", "FDA_ICH_M12_2024"),
    ("Ritonavir", "CYP", "CYP3A", "inhibitor", "strong", ">=5x", False, False, "Potent mechanism-based CYP3A inhibitor (pharmacokinetic booster).", "FDA_ICH_M12_2024"),
    ("Erythromycin", "CYP", "CYP3A", "inhibitor", "moderate", "2x-<5x", True, False, "FDA/EMA ICH M12 moderate index inhibitor of CYP3A.", "FDA_ICH_M12_2024"),
    ("Fluconazole", "CYP", "CYP3A", "inhibitor", "moderate", "2x-<5x", True, False, "FDA/EMA ICH M12 moderate index inhibitor of CYP3A (dose >=200 mg/day).", "FDA_ICH_M12_2024"),
    ("Verapamil", "CYP", "CYP3A", "inhibitor", "moderate", "2x-<5x", True, False, "FDA/EMA ICH M12 moderate index inhibitor of CYP3A.", "FDA_ICH_M12_2024"),
    ("Diltiazem", "CYP", "CYP3A", "inhibitor", "moderate", "2x-<5x", False, False, "Moderate clinical CYP3A inhibitor.", "EMA_ICH_M12_2024"),
    ("Rifampicin", "CYP", "CYP3A", "inducer", "strong", "decrease>=80%", True, False, "Primary FDA/EMA ICH M12 strong index inducer of CYP3A.", "FDA_ICH_M12_2024"),
    ("Carbamazepine", "CYP", "CYP3A", "inducer", "strong", "decrease>=80%", False, True, "Strong clinical CYP3A inducer; can cause treatment failure of CYP3A substrates.", "FDA_ICH_M12_2024"),
    ("Phenytoin", "CYP", "CYP3A", "inducer", "strong", "decrease>=80%", False, True, "Strong clinical CYP3A inducer and NTI antiepileptic.", "FDA_ICH_M12_2024"),
    ("Phenobarbital", "CYP", "CYP3A", "inducer", "strong", "decrease>=80%", False, True, "Strong clinical CYP3A inducer.", "EMA_DDI_2012"),
    ("Efavirenz", "CYP", "CYP3A", "inducer", "moderate", "decrease 50-<80%", False, False, "Moderate clinical CYP3A inducer.", "FDA_ICH_M12_2024"),
    ("Modafinil", "CYP", "CYP3A", "inducer", "moderate", "decrease 50-<80%", False, False, "Moderate clinical CYP3A inducer.", "FDA_ICH_M12_2024"),

    # --- CYP2D6 ---
    ("Desipramine", "CYP", "CYP2D6", "substrate", "sensitive", ">=5x with strong inhibitor", True, False, "FDA/EMA ICH M12 sensitive index substrate of CYP2D6.", "FDA_ICH_M12_2024"),
    ("Dextromethorphan", "CYP", "CYP2D6", "substrate", "sensitive", ">=5x with strong inhibitor", True, False, "FDA/EMA ICH M12 sensitive index substrate of CYP2D6.", "FDA_ICH_M12_2024"),
    ("Nebivolol", "CYP", "CYP2D6", "substrate", "sensitive", ">=5x with strong inhibitor", True, False, "FDA/EMA ICH M12 sensitive index substrate of CYP2D6.", "FDA_ICH_M12_2024"),
    ("Atomoxetine", "CYP", "CYP2D6", "substrate", "sensitive", ">=5x with strong inhibitor", False, False, "Sensitive CYP2D6 substrate; dose adjustment required with strong inhibitors.", "FDA_ICH_M12_2024"),
    ("Metoprolol", "CYP", "CYP2D6", "substrate", "moderate_sensitive", "2x-<5x with strong inhibitor", False, False, "Bradycardia and hypotension risk with strong CYP2D6 inhibitors.", "EMA_ICH_M12_2024"),
    ("Amitriptyline", "CYP", "CYP2D6", "substrate", "moderate_sensitive", "2x-<5x with strong inhibitor", False, False, "Increased anticholinergic/cardiac toxicity with CYP2D6 inhibitors.", "EMA_DDI_2012"),
    ("Risperidone", "CYP", "CYP2D6", "substrate", "moderate_sensitive", "2x-<5x with strong inhibitor", False, False, "Monitor for EPS/sedation with strong CYP2D6 inhibitors.", "FDA_ICH_M12_2024"),
    ("Codeine", "CYP", "CYP2D6", "substrate", "prodrug", "reduced active metabolite", False, False, "Prodrug requiring CYP2D6 activation to morphine; inhibitors cause loss of analgesia.", "EMA_DDI_2012"),
    ("Tramadol", "CYP", "CYP2D6", "substrate", "prodrug", "reduced active metabolite", False, False, "CYP2D6 generates active M1 opioid metabolite; inhibitors blunt analgesia and raise seizure/serotonin risk.", "EMA_DDI_2012"),
    ("Tamoxifen", "CYP", "CYP2D6", "substrate", "prodrug", "reduced endoxifen", False, False, "Strong CYP2D6 inhibitors (fluoxetine/paroxetine) reduce active endoxifen formation.", "EMA_DDI_2012"),
    ("Fluoxetine", "CYP", "CYP2D6", "inhibitor", "strong", ">=5x", True, False, "FDA/EMA ICH M12 strong index inhibitor of CYP2D6 (long washout via norfluoxetine).", "FDA_ICH_M12_2024"),
    ("Paroxetine", "CYP", "CYP2D6", "inhibitor", "strong", ">=5x", True, False, "FDA/EMA ICH M12 strong index inhibitor of CYP2D6.", "FDA_ICH_M12_2024"),
    ("Bupropion", "CYP", "CYP2D6", "inhibitor", "strong", ">=5x", False, False, "Strong clinical CYP2D6 inhibitor.", "FDA_ICH_M12_2024"),
    ("Quinidine", "CYP", "CYP2D6", "inhibitor", "strong", ">=5x", False, True, "Strong clinical CYP2D6 inhibitor.", "EMA_DDI_2012"),
    ("Terbinafine", "CYP", "CYP2D6", "inhibitor", "strong", ">=5x", False, False, "Strong clinical CYP2D6 inhibitor.", "FDA_ICH_M12_2024"),
    ("Mirabegron", "CYP", "CYP2D6", "inhibitor", "moderate", "2x-<5x", True, False, "FDA/EMA ICH M12 moderate index inhibitor of CYP2D6.", "FDA_ICH_M12_2024"),
    ("Duloxetine", "CYP", "CYP2D6", "inhibitor", "moderate", "2x-<5x", False, False, "Moderate clinical CYP2D6 inhibitor.", "FDA_ICH_M12_2024"),

    # --- CYP2C9 ---
    ("Warfarin", "CYP", "CYP2C9", "substrate", "moderate_sensitive", "2x-<5x (S-warfarin)", True, True, "FDA/EMA ICH M12 NTI index substrate (S-enantiomer); high bleeding risk with CYP2C9 inhibitors.", "FDA_ICH_M12_2024"),
    ("Tolbutamide", "CYP", "CYP2C9", "substrate", "moderate_sensitive", "2x-<5x", True, False, "FDA/EMA ICH M12 clinical index substrate of CYP2C9.", "FDA_ICH_M12_2024"),
    ("Glimepiride", "CYP", "CYP2C9", "substrate", "moderate_sensitive", "1.25x-<2x+", False, False, "Hypoglycemia risk when combined with CYP2C9 inhibitors like fluconazole.", "EMA_ICH_M12_2024"),
    ("Phenytoin", "CYP", "CYP2C9", "substrate", "moderate_sensitive", "NTI nonlinear PK", False, True, "NTI CYP2C9 substrate; small inhibition causes disproportionate neurotoxicity.", "EMA_DDI_2012"),
    ("Celecoxib", "CYP", "CYP2C9", "substrate", "moderate_sensitive", "2x-<5x", False, False, "Reduced clearance with fluconazole; halve celecoxib dose.", "FDA_ICH_M12_2024"),
    ("Fluconazole", "CYP", "CYP2C9", "inhibitor", "moderate", "2x-<5x", True, False, "FDA/EMA ICH M12 moderate index inhibitor of CYP2C9.", "FDA_ICH_M12_2024"),
    ("Amiodarone", "CYP", "CYP2C9", "inhibitor", "moderate", "2x-<5x", False, True, "Inhibits CYP2C9; markedly increases warfarin INR (long half-life).", "EMA_DDI_2012"),
    ("Sulfamethoxazole", "CYP", "CYP2C9", "inhibitor", "moderate", "1.25x-<5x", False, False, "Clinically significant CYP2C9 inhibition with warfarin and sulfonylureas.", "EMA_DDI_2012"),
    ("Rifampicin", "CYP", "CYP2C9", "inducer", "moderate", "decrease 50-<80%", True, False, "Clinical inducer of CYP2C9; significantly lowers warfarin and sulfonylurea levels.", "FDA_ICH_M12_2024"),

    # --- CYP2C19 ---
    ("Omeprazole", "CYP", "CYP2C19", "substrate", "sensitive", ">=5x with strong inhibitor", True, False, "FDA/EMA ICH M12 index substrate of CYP2C19.", "FDA_ICH_M12_2024"),
    ("Lansoprazole", "CYP", "CYP2C19", "substrate", "moderate_sensitive", "2x-<5x", True, False, "FDA/EMA ICH M12 index substrate of CYP2C19.", "FDA_ICH_M12_2024"),
    ("Clopidogrel", "CYP", "CYP2C19", "substrate", "prodrug", "reduced active thiol metabolite", False, False, "Prodrug requiring CYP2C19 bioactivation; avoid omeprazole/esomeprazole/fluvoxamine.", "EMA_ICH_M12_2024"),
    ("Escitalopram", "CYP", "CYP2C19", "substrate", "moderate_sensitive", "1.5x-2x+", False, False, "CYP2C19 inhibitors increase exposure and QT prolongation risk.", "EMA_DDI_2012"),
    ("Voriconazole", "CYP", "CYP2C19", "substrate", "sensitive", "2x-<5x+", False, True, "Polymorphic CYP2C19 substrate with NTI exposure-toxicity profile.", "EMA_ICH_M12_2024"),
    ("Fluvoxamine", "CYP", "CYP2C19", "inhibitor", "strong", ">=5x", True, False, "FDA/EMA ICH M12 strong index inhibitor of CYP2C19.", "FDA_ICH_M12_2024"),
    ("Fluconazole", "CYP", "CYP2C19", "inhibitor", "strong", ">=5x", False, False, "Strong clinical CYP2C19 inhibitor.", "FDA_ICH_M12_2024"),
    ("Omeprazole", "CYP", "CYP2C19", "inhibitor", "moderate", "2x-<5x", False, False, "Moderate CYP2C19 inhibitor; impairs clopidogrel bioactivation (prefer pantoprazole).", "EMA_ICH_M12_2024"),
    ("Esomeprazole", "CYP", "CYP2C19", "inhibitor", "moderate", "2x-<5x", False, False, "Moderate CYP2C19 inhibitor; impairs clopidogrel bioactivation (prefer pantoprazole).", "EMA_ICH_M12_2024"),
    ("Rifampicin", "CYP", "CYP2C19", "inducer", "strong", "decrease>=80%", True, False, "FDA/EMA ICH M12 strong index inducer of CYP2C19.", "FDA_ICH_M12_2024"),

    # --- CYP1A2 ---
    ("Caffeine", "CYP", "CYP1A2", "substrate", "sensitive", ">=5x with strong inhibitor", True, False, "FDA/EMA ICH M12 index substrate of CYP1A2.", "FDA_ICH_M12_2024"),
    ("Tizanidine", "CYP", "CYP1A2", "substrate", "sensitive", ">=5x with strong inhibitor", True, False, "FDA/EMA ICH M12 sensitive index substrate; contraindicated with ciprofloxacin/fluvoxamine.", "FDA_ICH_M12_2024"),
    ("Theophylline", "CYP", "CYP1A2", "substrate", "sensitive", "2x-<5x+", False, True, "NTI bronchodilator; seizures/arrhythmias with strong CYP1A2 inhibitors.", "EMA_DDI_2012"),
    ("Clozapine", "CYP", "CYP1A2", "substrate", "sensitive", "2x-<5x+", False, True, "NTI antipsychotic; severe toxicity with fluvoxamine or ciprofloxacin.", "EMA_DDI_2012"),
    ("Olanzapine", "CYP", "CYP1A2", "substrate", "moderate_sensitive", "1.5x-2x+", False, False, "Exposure increases with CYP1A2 inhibitors like fluvoxamine/ciprofloxacin.", "EMA_DDI_2012"),
    ("Fluvoxamine", "CYP", "CYP1A2", "inhibitor", "strong", ">=5x", True, False, "FDA/EMA ICH M12 strong index inhibitor of CYP1A2.", "FDA_ICH_M12_2024"),
    ("Ciprofloxacin", "CYP", "CYP1A2", "inhibitor", "strong", ">=5x", False, False, "Strong clinical CYP1A2 inhibitor; avoid with tizanidine, clozapine, theophylline.", "FDA_ICH_M12_2024"),

    # --- CYP2C8 ---
    ("Repaglinide", "CYP", "CYP2C8", "substrate", "sensitive", ">=5x with strong inhibitor", True, False, "FDA/EMA ICH M12 index substrate of CYP2C8; severe hypoglycemia with gemfibrozil/clopidogrel.", "FDA_ICH_M12_2024"),
    ("Pioglitazone", "CYP", "CYP2C8", "substrate", "moderate_sensitive", "2x-<5x", False, False, "Moderately sensitive CYP2C8 substrate; cap dose with gemfibrozil.", "FDA_ICH_M12_2024"),
    ("Gemfibrozil", "CYP", "CYP2C8", "inhibitor", "strong", ">=5x", True, False, "FDA/EMA ICH M12 strong index inhibitor of CYP2C8 (via glucuronide metabolite).", "FDA_ICH_M12_2024"),
    ("Clopidogrel", "CYP", "CYP2C8", "inhibitor", "moderate", "2x-<5x", True, False, "FDA/EMA ICH M12 moderate index inhibitor of CYP2C8 (via acyl-beta-D-glucuronide).", "FDA_ICH_M12_2024"),

    # --- TRANSPORTERS (ICH M12: clinical substrate/inhibitor/inducer) ---
    ("Digoxin", "TRANSPORTER", "P-gp", "substrate", "clinical", "NTI clinical index", True, True, "Primary FDA/EMA ICH M12 P-gp index substrate; narrow therapeutic index.", "FDA_ICH_M12_2024"),
    ("Dabigatran etexilate", "TRANSPORTER", "P-gp", "substrate", "clinical", "clinical index", True, True, "FDA/EMA ICH M12 P-gp index substrate; bleeding risk with P-gp inhibitors.", "FDA_ICH_M12_2024"),
    ("Fexofenadine", "TRANSPORTER", "P-gp", "substrate", "clinical", "clinical", False, False, "Clinical P-gp / OATP substrate.", "EMA_ICH_M12_2024"),
    ("Colchicine", "TRANSPORTER", "P-gp", "substrate", "clinical", "NTI clinical", False, True, "P-gp + CYP3A4 substrate; severe toxicity with P-gp inhibitors.", "FDA_ICH_M12_2024"),
    ("Rivaroxaban", "TRANSPORTER", "P-gp", "substrate", "clinical", "clinical", False, True, "P-gp + CYP3A4 substrate.", "EMA_ICH_M12_2024"),
    ("Apixaban", "TRANSPORTER", "P-gp", "substrate", "clinical", "clinical", False, True, "P-gp + CYP3A4 substrate.", "EMA_ICH_M12_2024"),
    ("Amiodarone", "TRANSPORTER", "P-gp", "inhibitor", "clinical", "clinical", False, True, "Clinical P-gp inhibitor; halve digoxin dose when initiating.", "FDA_ICH_M12_2024"),
    ("Clarithromycin", "TRANSPORTER", "P-gp", "inhibitor", "clinical", "clinical", True, False, "Clinical P-gp inhibitor (plus strong CYP3A inhibitor).", "FDA_ICH_M12_2024"),
    ("Ciclosporin", "TRANSPORTER", "P-gp", "inhibitor", "clinical", "clinical", True, True, "Broad clinical P-gp, OATP1B1/1B3, and BCRP inhibitor.", "FDA_ICH_M12_2024"),
    ("Itraconazole", "TRANSPORTER", "P-gp", "inhibitor", "clinical", "clinical", True, False, "Clinical P-gp inhibitor (plus strong CYP3A inhibitor).", "FDA_ICH_M12_2024"),
    ("Verapamil", "TRANSPORTER", "P-gp", "inhibitor", "clinical", "clinical", True, False, "Clinical P-gp inhibitor; increases digoxin and dabigatran exposure.", "FDA_ICH_M12_2024"),
    ("Quinidine", "TRANSPORTER", "P-gp", "inhibitor", "clinical", "clinical", True, True, "Clinical P-gp inhibitor.", "FDA_ICH_M12_2024"),
    ("Ritonavir", "TRANSPORTER", "P-gp", "inhibitor", "clinical", "clinical", False, False, "Clinical P-gp inhibitor.", "FDA_ICH_M12_2024"),
    ("Rifampicin", "TRANSPORTER", "P-gp", "inducer", "clinical", "clinical", True, False, "Clinical P-gp inducer; lowers digoxin and DOAC plasma levels.", "FDA_ICH_M12_2024"),
    ("Carbamazepine", "TRANSPORTER", "P-gp", "inducer", "clinical", "clinical", False, True, "Clinical P-gp inducer; lowers DOAC exposure.", "EMA_ICH_M12_2024"),

    # --- OATP1B1 / OATP1B3 & BCRP ---
    ("Rosuvastatin", "TRANSPORTER", "OATP1B1", "substrate", "clinical", "clinical index", True, False, "ICH M12 OATP1B1/BCRP substrate; myopathy risk with ciclosporin/gemfibrozil.", "FDA_ICH_M12_2024"),
    ("Rosuvastatin", "TRANSPORTER", "BCRP", "substrate", "clinical", "clinical index", True, False, "ICH M12 BCRP index substrate.", "FDA_ICH_M12_2024"),
    ("Atorvastatin", "TRANSPORTER", "OATP1B1", "substrate", "clinical", "clinical", False, False, "Hepatic uptake via OATP1B1; avoid with ciclosporin/rifampicin single-dose.", "EMA_ICH_M12_2024"),
    ("Pitavastatin", "TRANSPORTER", "OATP1B1", "substrate", "clinical", "clinical index", True, False, "Sensitive OATP1B1 clinical substrate.", "FDA_ICH_M12_2024"),
    ("Pravastatin", "TRANSPORTER", "OATP1B1", "substrate", "clinical", "clinical", False, False, "Clinical OATP1B1 substrate.", "EMA_ICH_M12_2024"),
    ("Telmisartan", "TRANSPORTER", "OATP1B3", "substrate", "clinical", "clinical", False, False, "Clinical OATP1B3 substrate.", "EMA_ICH_M12_2024"),
    ("Ciclosporin", "TRANSPORTER", "OATP1B1", "inhibitor", "clinical", "clinical index", True, True, "Clinical OATP1B1 inhibitor; major statin exposure increase.", "FDA_ICH_M12_2024"),
    ("Ciclosporin", "TRANSPORTER", "BCRP", "inhibitor", "clinical", "clinical", False, True, "Clinical BCRP inhibitor.", "FDA_ICH_M12_2024"),
    ("Gemfibrozil", "TRANSPORTER", "OATP1B1", "inhibitor", "clinical", "clinical", False, False, "Inhibits OATP1B1 + CYP2C8; avoid with statins/repaglinide.", "EMA_ICH_M12_2024"),
    ("Rifampicin", "TRANSPORTER", "OATP1B1", "inhibitor", "clinical", "single-dose inhibition", True, False, "Acute/single-dose rifampicin potently inhibits OATP1B1/1B3.", "FDA_ICH_M12_2024"),

    # --- OAT1/OAT3 & OCT2/MATE1 ---
    ("Methotrexate", "TRANSPORTER", "OAT3", "substrate", "clinical", "NTI renal secretion", False, True, "NTI drug; OAT1/3 inhibitors (probenecid, NSAIDs) cause severe myelosuppression.", "EMA_ICH_M12_2024"),
    ("Furosemide", "TRANSPORTER", "OAT1/OAT3", "substrate", "clinical", "clinical index", True, False, "ICH M12 OAT1/OAT3 substrate.", "FDA_ICH_M12_2024"),
    ("Probenecid", "TRANSPORTER", "OAT3", "inhibitor", "clinical", "clinical index", True, False, "FDA/EMA ICH M12 clinical index inhibitor of OAT1/OAT3.", "FDA_ICH_M12_2024"),
    ("Metformin", "TRANSPORTER", "OCT2/MATE1", "substrate", "clinical", "clinical index", True, False, "FDA/EMA ICH M12 renal OCT2/MATE1 index substrate; lactic acidosis risk if renal clearance blocked.", "FDA_ICH_M12_2024"),
    ("Dolutegravir", "TRANSPORTER", "OCT2/MATE1", "inhibitor", "clinical", "clinical", False, False, "Inhibits renal OCT2/MATE1; cap metformin dose at 1000 mg/day.", "FDA_ICH_M12_2024"),
    ("Cimetidine", "TRANSPORTER", "OCT2/MATE1", "inhibitor", "clinical", "clinical index", True, False, "FDA/EMA ICH M12 clinical index inhibitor of OCT2/MATE1.", "FDA_ICH_M12_2024"),
    ("Trimethoprim", "TRANSPORTER", "OCT2/MATE1", "inhibitor", "clinical", "clinical", False, False, "Inhibits MATE1/OCT2; increases metformin exposure.", "EMA_ICH_M12_2024"),
]

ALIASES = {
    "cyclosporine": "ciclosporin",
    "rifampin": "rifampicin",
    "dabigatran": "dabigatran etexilate",
    "phenobarbitone": "phenobarbital",
}


def resolve_ing(name: str, existing: dict[str, str]) -> str | None:
    k = re.sub(r"\s+", " ", name.strip().lower())
    if k in existing:
        return existing[k]
    if k in ALIASES and ALIASES[k] in existing:
        return existing[ALIASES[k]]
    # Prefix fallback for salt forms (e.g., dabigatran etexilate)
    for ex_name, ex_id in existing.items():
        if ex_name.startswith(k + " "):
            return ex_id
    return None


def main() -> None:
    with psycopg.connect(DEFAULT_DB_URL) as conn:
        with conn.cursor() as cur:
            # 1. Upsert all 5 scientific references
            cur.executemany(
                """
                INSERT INTO scientific_references
                    (ref_code, title, organization, publication_year, category, citation_text, url)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (ref_code) DO UPDATE SET
                    title            = EXCLUDED.title,
                    organization     = EXCLUDED.organization,
                    publication_year = EXCLUDED.publication_year,
                    category         = EXCLUDED.category,
                    citation_text    = EXCLUDED.citation_text,
                    url              = EXCLUDED.url
                """,
                SCIENTIFIC_REFERENCES,
            )

            # 2. Load existing ingredients map
            cur.execute("SELECT LOWER(generic_name::text), ingredient_id FROM ingredients")
            existing = dict(cur.fetchall())

            batch = []
            unmatched = []
            for name, ptype, pname, role, potency, band, is_idx, is_nti, note, ref in ICH_M12_MECHANISMS:
                ing_id = resolve_ing(name, existing)
                if not ing_id:
                    unmatched.append(name)
                    continue
                batch.append((ing_id, ptype, pname, role, potency, band, is_idx, is_nti, note, ref))

            cur.executemany(
                """
                INSERT INTO ingredient_pk_mechanisms (
                    ingredient_id, pathway_type, pathway_name, role,
                    potency_or_class, auc_change_band, is_regulatory_index,
                    is_nti, clinical_note, ref_code
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (ingredient_id, pathway_name, role) DO UPDATE SET
                    pathway_type        = EXCLUDED.pathway_type,
                    potency_or_class    = EXCLUDED.potency_or_class,
                    auc_change_band     = EXCLUDED.auc_change_band,
                    is_regulatory_index = EXCLUDED.is_regulatory_index,
                    is_nti              = EXCLUDED.is_nti,
                    clinical_note       = EXCLUDED.clinical_note,
                    ref_code            = EXCLUDED.ref_code
                """,
                batch,
            )

    print(f"Scientific References seeded : {len(SCIENTIFIC_REFERENCES)}")
    print(f"ICH M12 / EMA PK rows loaded : {len(batch)}")
    if unmatched:
        print(f"Unmatched ingredient names   : {sorted(set(unmatched))}")


if __name__ == "__main__":
    main()
