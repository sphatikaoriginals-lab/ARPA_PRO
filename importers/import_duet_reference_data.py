"""Load the three ARPA reference workbooks into the database.

Source: the workbooks in "ARPA Unified Datasource" on the Desktop --

  ARPA_Pro_CYP_engine_reference_data_Dec2026.xlsx   FDA CYP/transporter lists,
      NTI drugs, prodrugs, fe, fm, Fg, inhibition strength, observed AUC ratios
  ARPA_Pro_enzyme_protein_constants_Dec2026.xlsx    8,609 measured ChEMBL
      constants against the 5 core CYPs and the main transporters
  ARPA_Pro_pharmacodynamics_Dec2026.xlsx            ChEMBL mechanisms of
      action: 1,286 ingredient -> target rows over 404 targets

What this does NOT do: invent a name match. An ingredient is found by its WHO
name, by a synonym already in the database, or by one of the few spelling
variants in ALIASES below. A name that is a combination of two molecules
("lopinavir and ritonavir"), or that ARPA does not carry, is written to
data_sources/duet_import_skipped.csv and loaded nowhere.

Nothing here is clinician reviewed: every row keeps reviewed_by NULL.

    .venv/bin/python importers/import_duet_reference_data.py --dry-run
    .venv/bin/python importers/import_duet_reference_data.py        # writes

Re-runnable: each table is keyed so a second run updates instead of doubling.
Take a pg_dump first.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import openpyxl  # noqa: E402
import psycopg  # noqa: E402

import config  # noqa: E402

BOOK_DIR = Path(config.DUET_REFERENCE_DIR)
CYP_BOOK = "ARPA_Pro_CYP_engine_reference_data_Dec2026.xlsx"
CONST_BOOK = "ARPA_Pro_enzyme_protein_constants_Dec2026.xlsx"
PD_BOOK = "ARPA_Pro_pharmacodynamics_Dec2026.xlsx"
PK_BOOK = "ARPA_Pro_PK_pathways_Dec2026.xlsx"

SKIP_CSV = Path(__file__).resolve().parent.parent / "data_sources" / "duet_import_skipped.csv"

REFS = [
    ("FDA_CYP_TABLE", "Drugs that Interact with CYP Enzymes and Transporter Systems",
     "U.S. Food and Drug Administration", 2026, "PK_REGULATORY",
     "FDA table of clinical CYP and transporter inhibitors, inducers and substrates; "
     "page last updated 29 May 2026.",
     "https://www.fda.gov/drugs/drug-interactions-labeling/"
     "drug-development-and-drug-interactions-table-substrates-inhibitors-and-inducers"),
    ("CHEMBL_V34", "ChEMBL Database Release 34 — measured activities and drug mechanisms",
     "EMBL-EBI", 2026, "MOLECULAR",
     "ChEMBL v34, read through the ChEMBL connector on 23 December 2026.",
     "https://www.ebi.ac.uk/chembl/"),
]

# Spelling variants only: a different name for the SAME single molecule.
# Never a combination, never a near-relative.
ALIASES = {
    "rifampin": "rifampicin",
    "ethinyl estradiol": "ethinylestradiol",
    "ethinyl oestradiol": "ethinylestradiol",
    "cyclosporine": "ciclosporin",
    "cyclosporin a": "ciclosporin",
    "acetylsalicylic acid": "aspirin",
    "amphetamine (dextroamphetamine)": "dexamfetamine",
    "diprophylline (dyphylline)": "dyphylline",
    "choline theophylline": "choline theophyllinate",
    "n-acetylprocainamide": "acecainide",
    "oestradiol": "estradiol",
    "paracetamol (acetaminophen)": "paracetamol",
    "acetaminophen": "paracetamol",
    "salbutamol (albuterol)": "salbutamol",
    "albuterol": "salbutamol",
    "frusemide": "furosemide",
    "glyburide": "glibenclamide",
    "meperidine": "pethidine",
    "levothyroxine (t4)": "levothyroxine",
    "liothyronine (t3)": "liothyronine",
    "cephalexin": "cefalexin",
    "penicillin g (benzylpenicillin)": "benzylpenicillin",
    "pamidronate disodium": "pamidronic acid",
    # One enantiomer of a molecule ARPA carries whole.
    "s-mephenytoin": "mephenytoin",
    "r-venlafaxine": "venlafaxine",
    "s-venlafaxine": "venlafaxine",
    # The prodrug is what is prescribed; ARPA carries only that form.
    "adefovir": "adefovir dipivoxil",
}

# One molecule written as several names in one cell. Only for rows where every
# name is the SAME active moiety, so each of ARPA's salt forms gets the row.
ONE_MOLECULE_MANY_NAMES = {
    "valproate / valproic acid / divalproex": ["valproic acid", "valproate sodium", "divalproex sodium"],
}

# A name holding any of these is more than one molecule: never resolved to one.
COMBINATION = re.compile(r"\b(and|with|plus)\b|/|\+", re.I)

TARGET_CLASS_RULES = [
    ("TRANSPORTER", re.compile(r"transport|p-glycoprotein|\bslc|\babc[bcg]|efflux|pump|symport|exchanger", re.I)),
    ("ION_CHANNEL", re.compile(r"channel", re.I)),
    ("NUCLEAR_RECEPTOR", re.compile(r"nuclear receptor|steroid receptor|glucocorticoid receptor|"
                                   r"androgen receptor|estrogen receptor|progesterone receptor|"
                                   r"mineralocorticoid receptor|retinoic acid receptor|thyroid hormone receptor|"
                                   r"peroxisome proliferator|vitamin d receptor|pregnane x", re.I)),
    ("RECEPTOR", re.compile(r"receptor", re.I)),
    ("ENZYME", re.compile(r"ase\b|enzyme|cytochrome|kinase|protease|polymerase|synthase|reductase|oxidase", re.I)),
]


def target_class(pref_name: str, target_type: str) -> str:
    text = f"{pref_name or ''} {target_type or ''}"
    for label, pattern in TARGET_CLASS_RULES:
        if pattern.search(text):
            return label
    return "STRUCTURAL_OR_OTHER"


def num(value):
    """A number, or None. Text such as 'ND' or '>5' is not a number."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    try:
        return float(text)
    except ValueError:
        return None


def boolean(value):
    text = str(value or "").strip().lower()
    if text in ("yes", "true", "y"):
        return True
    if text in ("no", "false", "n"):
        return False
    return None


def sheet(book: str, name: str) -> list[dict]:
    wb = openpyxl.load_workbook(BOOK_DIR / book, read_only=True, data_only=True)
    ws = wb[name]
    rows = ws.iter_rows(values_only=True)
    header = [str(h).strip() if h is not None else "" for h in next(rows)]
    out = [dict(zip(header, r)) for r in rows if r and any(c is not None for c in r)]
    wb.close()
    return out


class Names:
    """WHO name -> ingredient_id, with the database's own synonyms."""

    def __init__(self, cur: psycopg.Cursor):
        cur.execute("SELECT lower(generic_name::text), ingredient_id FROM ingredients")
        self.by_name = dict(cur.fetchall())
        cur.execute(
            "SELECT lower(synonym::text), entity_id FROM drug_synonyms WHERE entity_type = 'ingredient'"
        )
        for synonym, ing_id in cur.fetchall():
            self.by_name.setdefault(synonym, ing_id)
        self.skipped: list[tuple[str, str, str]] = []

    def find(self, raw, where: str) -> str | None:
        name = str(raw or "").strip()
        if not name:
            return None
        key = name.lower()
        key = ALIASES.get(key, key)
        found = self.by_name.get(key)
        if found:
            return found
        # "metoprolol tartrate" -> metoprolol, only when the first word alone is a
        # molecule ARPA knows and the rest is a salt or ester.
        head = key.split()[0]
        if not COMBINATION.search(key) and len(head) >= 5 and head in self.by_name:
            return self.by_name[head]
        reason = "more than one molecule in the name" if COMBINATION.search(key) else "not an ARPA ingredient"
        self.skipped.append((where, name, reason))
        return None

    def find_all(self, raw, where: str) -> list[str]:
        """Every ARPA ingredient a cell names: the salt forms of one molecule."""
        key = str(raw or "").strip().lower()
        if key in ONE_MOLECULE_MANY_NAMES:
            found = [self.by_name[n] for n in ONE_MOLECULE_MANY_NAMES[key] if n in self.by_name]
            if found:
                return found
        one = self.find(raw, where)
        return [one] if one else []


def upsert_refs(cur: psycopg.Cursor) -> None:
    for row in REFS:
        cur.execute(
            """
            INSERT INTO scientific_references
                (ref_code, title, organization, publication_year, category, citation_text, url)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (ref_code) DO UPDATE SET citation_text = EXCLUDED.citation_text
            """,
            row,
        )


def load_pk_mechanisms(cur, names: Names) -> dict[str, int]:
    """FDA perpetrator, substrate and transporter lists -> ingredient_pk_mechanisms."""
    counts = {"perpetrators": 0, "substrates": 0, "transporters": 0}
    SUBSTRATE_CLASS = {"sensitive": "sensitive", "moderately sensitive": "moderate_sensitive"}
    BAND = {"sensitive": ">=5x with a strong inhibitor",
            "moderate_sensitive": "2x to <5x with a strong inhibitor"}

    cur.execute("SELECT ingredient_id, generic_name::text FROM ingredients")
    arpa_name = dict(cur.fetchall())

    def write(ing_id, kind, pathway, role, potency, band, note, source_date, listed_as=None):
        if listed_as and listed_as.strip().lower() != (arpa_name.get(ing_id) or "").lower():
            note = f"{note}; the FDA table lists this as \"{listed_as.strip()}\""
        cur.execute(
            """
            INSERT INTO ingredient_pk_mechanisms
                (ingredient_id, pathway_type, pathway_name, role, potency_or_class,
                 auc_change_band, is_regulatory_index, is_nti, clinical_note, ref_code)
            VALUES (%s, %s, %s, %s, %s, %s, FALSE, FALSE, %s, 'FDA_CYP_TABLE')
            ON CONFLICT (ingredient_id, pathway_name, role) DO UPDATE SET
                potency_or_class = EXCLUDED.potency_or_class,
                auc_change_band  = COALESCE(EXCLUDED.auc_change_band, ingredient_pk_mechanisms.auc_change_band),
                clinical_note    = EXCLUDED.clinical_note
            """,
            (ing_id, kind, pathway, role, potency, band, f"{note} (FDA table, {source_date})"),
        )

    for row in sheet(CYP_BOOK, "1 Perpetrators"):
        ing_id = names.find(row["Drug"], "CYP perpetrators")
        if not ing_id:
            continue
        strength = str(row["Strength"]).strip().lower()
        write(ing_id, "CYP", str(row["Enzyme"]).strip(), str(row["Role"]).strip().lower(),
              strength, None, f"FDA classifies this as a {strength} {row['Role']} of {row['Enzyme']}",
              row.get("Source date"), str(row["Drug"]))
        counts["perpetrators"] += 1

    for row in sheet(CYP_BOOK, "1b CYP substrates"):
        ing_id = names.find(row["Drug"], "CYP substrates")
        if not ing_id:
            continue
        klass = SUBSTRATE_CLASS.get(str(row["Substrate class"]).strip().lower())
        if not klass:
            continue
        write(ing_id, "CYP", str(row["Enzyme"]).strip(), "substrate", klass, BAND[klass],
              f"FDA lists this as a {row['Substrate class']} substrate of {row['Enzyme']}",
              row.get("Source date"), str(row["Drug"]))
        counts["substrates"] += 1

    for row in sheet(CYP_BOOK, "1c Transporters"):
        ing_id = names.find(row["Drug"], "transporters")
        if not ing_id:
            continue
        write(ing_id, "TRANSPORTER", str(row["Transporter"]).strip(), str(row["Role"]).strip().lower(),
              "clinical", None,
              f"FDA lists this as a clinical {row['Role']} of {row['Transporter']}", row.get("Source date"),
              str(row["Drug"]))
        counts["transporters"] += 1
    return counts


def load_nti(cur, names: Names) -> int:
    """NTI drugs: own table, and the is_nti flag the audit already reads."""
    agencies = ["FDA", "EMA", "PMDA Japan", "MFDS Korea", "Health Canada", "EDA Egypt",
                "JFDA Jordan", "SFDA Saudi", "HK DO", "China expert consensus"]
    written = 0
    for row in sheet(CYP_BOOK, "2a NTI drugs"):
        detail = "; ".join(f"{a}: {row[a]}" for a in agencies if row.get(a))
        for ing_id in names.find_all(row["Drug"], "NTI drugs"):
            cur.execute(
            """
                INSERT INTO ingredient_nti_status
                    (ingredient_id, therapeutic_class, agencies_listing, agency_detail, source, source_date)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (ingredient_id) DO UPDATE SET
                    therapeutic_class = EXCLUDED.therapeutic_class,
                    agencies_listing  = EXCLUDED.agencies_listing,
                    agency_detail     = EXCLUDED.agency_detail,
                    source            = EXCLUDED.source
                """,
                (ing_id, row.get("Therapeutic class"), int(num(row.get("No. of agencies listing it")) or 0),
                 detail or "no agency named", row.get("Source"), row.get("Source date")),
            )
            # The audit reads NTI off the PK mechanism rows, so keep that in step.
            cur.execute(
                "UPDATE ingredient_pk_mechanisms SET is_nti = TRUE WHERE ingredient_id = %s", (ing_id,)
            )
            written += 1
    return written


def load_prodrugs(cur, names: Names) -> int:
    written = 0
    for row in sheet(CYP_BOOK, "2b Prodrugs"):
        ing_id = names.find(row["Prodrug"], "prodrugs")
        if not ing_id or not row.get("Active metabolite") or not row.get("Activating CYP"):
            continue
        cur.execute(
            """
            INSERT INTO ingredient_prodrug_activation
                (ingredient_id, active_metabolite, activating_enzyme, clinically_used, evidence_type, source)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (ingredient_id) DO UPDATE SET
                active_metabolite = EXCLUDED.active_metabolite,
                activating_enzyme = EXCLUDED.activating_enzyme,
                clinically_used   = EXCLUDED.clinically_used,
                source            = EXCLUDED.source
            """,
            (ing_id, str(row["Active metabolite"]), str(row["Activating CYP"]),
             boolean(row.get("Clinically used")), row.get("Evidence type"), row.get("Source")),
        )
        written += 1
    return written


def load_fe(cur, names: Names) -> int:
    written = 0
    for row in sheet(CYP_BOOK, "3 fe fraction excreted"):
        ing_id = names.find(row["Drug"], "fe excretion")
        if not ing_id:
            continue
        cur.execute(
            """
            INSERT INTO ingredient_excretion_fraction
                (ingredient_id, bddcs_class, fe_percent, fe_fraction, max_metabolised,
                 evidence_type, source, source_date, primary_refs)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (ingredient_id) DO UPDATE SET
                bddcs_class = EXCLUDED.bddcs_class, fe_percent = EXCLUDED.fe_percent,
                fe_fraction = EXCLUDED.fe_fraction, max_metabolised = EXCLUDED.max_metabolised,
                source = EXCLUDED.source
            """,
            (ing_id, str(row.get("BDDCS class") or "") or None, num(row.get("Human fe (% of dose)")),
             num(row.get("fe (fraction)")), num(row.get("1 - fe (upper bound on fm, all routes)")),
             row.get("Evidence type"), row.get("Source"), row.get("Source date"),
             str(row.get("Primary refs as printed in source") or "") or None),
        )
        written += 1
    return written


def load_fm(cur, names: Names) -> int:
    written = 0
    for row in sheet(CYP_BOOK, "4 fm by enzyme"):
        ing_id = names.find(row["Drug"], "fm by enzyme")
        fm = num(row.get("fm"))
        if not ing_id or fm is None:
            continue
        cur.execute(
            """
            INSERT INTO ingredient_metabolic_fraction
                (ingredient_id, enzyme, route, fm, evidence_type, source, source_date, note)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (ingredient_id, enzyme, route, source) DO UPDATE SET
                fm = EXCLUDED.fm, evidence_type = EXCLUDED.evidence_type, note = EXCLUDED.note
            """,
            (ing_id, str(row["Enzyme"]).strip(), str(row["Route the value applies to"]).strip(), fm,
             row.get("Evidence type"), row.get("Source"), row.get("Source date"), row.get("Note")),
        )
        written += 1
    return written


def load_fg(cur, names: Names) -> int:
    written = 0
    for row in sheet(CYP_BOOK, "5 Fg CYP3A4 substrates"):
        ing_id = names.find(row["Drug"], "Fg gut availability")
        if not ing_id:
            continue
        cur.execute(
            """
            INSERT INTO ingredient_gut_availability
                (ingredient_id, fg_model, fg_observed, fh_hepatic, is_pgp_substrate, fm_cyp3a4,
                 evidence_type, source, source_date)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (ingredient_id) DO UPDATE SET
                fg_model = EXCLUDED.fg_model, fg_observed = EXCLUDED.fg_observed,
                fh_hepatic = EXCLUDED.fh_hepatic, is_pgp_substrate = EXCLUDED.is_pgp_substrate,
                fm_cyp3a4 = EXCLUDED.fm_cyp3a4, source = EXCLUDED.source
            """,
            (ing_id, num(row.get("Fg (model value)")), num(row.get("Fg (observed, where reported)")),
             num(row.get("Fh hepatic availability")), boolean(row.get("P-gp substrate")),
             num(row.get("fm CYP3A4")), row.get("Evidence type"), row.get("Source"), row.get("Source date")),
        )
        written += 1
    return written


def load_strength(cur, names: Names) -> int:
    written = 0
    for row in sheet(CYP_BOOK, "6 IR inhibitor strength"):
        ing_id = names.find(row["Perpetrator"], "inhibition strength")
        if not ing_id:
            continue
        role_text = str(row["Role"]).strip()
        role = "inducer" if "induc" in role_text.lower() else "inhibitor"
        enzyme = role_text.replace(" inhibitor", "").replace(" inducer", "").strip()
        cur.execute(
            """
            INSERT INTO perpetrator_effect_strength
                (ingredient_id, enzyme, role, value_single, value_monte_carlo, ci_95,
                 evidence_type, source, source_date)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (ingredient_id, enzyme, role) DO UPDATE SET
                value_single = EXCLUDED.value_single, value_monte_carlo = EXCLUDED.value_monte_carlo,
                ci_95 = EXCLUDED.ci_95, source = EXCLUDED.source
            """,
            (ing_id, enzyme, role, num(row.get("IR or IC (single calculation)")),
             num(row.get("IR or IC (Monte Carlo geometric mean)")), str(row.get("95% CI") or "") or None,
             row.get("Evidence type"), row.get("Source"), row.get("Source date")),
        )
        written += 1
    return written


def load_aucr(cur, names: Names) -> int:
    written = 0
    for row in sheet(CYP_BOOK, "7 Validation AUCR pairs"):
        obj = names.find(row["Object drug"], "observed AUC ratios")
        perp = names.find(row["Precipitant"], "observed AUC ratios")
        ratio = num(row.get("Observed AUC ratio"))
        if not obj or not perp or ratio is None:
            continue
        cur.execute(
            """
            INSERT INTO ddi_observed_aucr
                (object_ingredient_id, perp_ingredient_id, object_route, perp_route, observed_aucr,
                 range_note, evidence_type, primary_reference, compilation_source)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (object_ingredient_id, perp_ingredient_id, object_route, perp_route, primary_reference)
            DO UPDATE SET observed_aucr = EXCLUDED.observed_aucr, range_note = EXCLUDED.range_note
            """,
            (obj, perp, str(row.get("Object route") or "") or None,
             str(row.get("Precipitant route") or "") or None, ratio,
             str(row.get("Range or note as printed") or "") or None, row.get("Evidence type"),
             str(row.get("Primary reference") or "not named"), str(row.get("Compilation source") or "")),
        )
        written += 1
    return written


def load_targets_and_actions(cur, names: Names) -> dict[str, int]:
    """ChEMBL mechanisms of action -> biological_targets + ingredient_target_actions."""
    counts = {"targets": 0, "actions": 0}
    for row in sheet(PD_BOOK, "Target dictionary"):
        target_id = str(row["Target (ChEMBL id)"] or "").strip()
        pref = str(row.get("Target name") or "").strip()
        if not target_id or not pref:
            continue
        organism = str(row.get("Organism") or "").strip() or "Unknown"
        cur.execute(
            """
            INSERT INTO biological_targets
                (target_id, chembl_target_id, pref_name, target_type, target_class, organism,
                 is_human, primary_gene_symbol, primary_uniprot_id, source)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'ChEMBL_34')
            ON CONFLICT (target_id) DO UPDATE SET
                pref_name = EXCLUDED.pref_name, updated_at = NOW()
            """,
            (target_id, target_id, pref, str(row.get("Target type") or "UNKNOWN"),
             target_class(pref, str(row.get("Target type") or "")), organism,
             organism == "Homo sapiens",
             str(row.get("Gene symbol(s)") or "").split(";")[0].strip() or None,
             str(row.get("UniProt accession(s)") or "").split(";")[0].strip() or None),
        )
        counts["targets"] += 1

    for row in sheet(PD_BOOK, "Target actions"):
        ing_id = names.find(row["Ingredient"], "PD target actions")
        target_id = str(row.get("Target (ChEMBL id)") or "").strip()
        action = str(row.get("Action at this target") or "").strip().upper()
        if not ing_id or not target_id or not action:
            continue
        cur.execute("SELECT 1 FROM biological_targets WHERE target_id = %s", (target_id,))
        if not cur.fetchone():
            continue
        cur.execute(
            """
            INSERT INTO ingredient_target_actions
                (ingredient_id, target_id, molecule_chembl_id, action_type, mechanism_of_action,
                 direct_interaction, molecular_mechanism, disease_efficacy, selectivity_comment,
                 binding_site_name, match_method, evidence_source, ref_code)
            VALUES (%s, %s, %s, %s, %s, %s, NULL, TRUE, %s, %s, 'EXACT_NAME', 'ChEMBL_34', 'CHEMBL_V34')
            ON CONFLICT (ingredient_id, target_id, action_type) DO UPDATE SET
                mechanism_of_action = EXCLUDED.mechanism_of_action,
                selectivity_comment = EXCLUDED.selectivity_comment,
                updated_at = NOW()
            """,
            (ing_id, target_id, str(row.get("ChEMBL molecule") or "") or None, action,
             str(row.get("Mechanism of action (as stated)") or action),
             boolean(row.get("Direct interaction")),
             str(row.get("Selectivity note") or "") or None,
             str(row.get("Binding site note") or "") or None),
        )
        counts["actions"] += 1
    return counts


def load_constants(cur, names: Names) -> int:
    """8,609 measured activities. Replaced whole, so a re-run cannot double them."""
    check_reason = {}
    for row in sheet(CONST_BOOK, "Check these"):
        key = (str(row.get("Ingredient") or "").lower(), str(row.get("Target") or ""),
               str(row.get("Assay ChEMBL id") or ""))
        check_reason[key] = row.get("Why it needs a human eye")

    cur.execute("DELETE FROM ingredient_target_constants WHERE source = 'ChEMBL v34 via connector'")
    written = 0
    for row in sheet(CONST_BOOK, "Constants"):
        ing_id = names.find(row["Ingredient (WHO name)"], "measured constants")
        if not ing_id:
            continue
        key = (str(row["Ingredient (WHO name)"]).lower(), str(row.get("Target") or ""),
               str(row.get("Assay ChEMBL id") or ""))
        reason = check_reason.get(key)
        year = num(row.get("Year"))
        cur.execute(
            """
            INSERT INTO ingredient_target_constants
                (ingredient_id, target_label, molecule_chembl_id, target_chembl_id, evidence_grade,
                 measurement, relation, value, units, pchembl, verdict_text, assay_description,
                 assay_type, assay_chembl_id, paper_chembl_id, journal, publication_year,
                 validity_flag, depositor_comment, chembl_record_count, needs_human_check,
                 check_reason, source, source_date)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (ing_id, str(row.get("Target") or "unnamed"), str(row.get("ChEMBL molecule") or "") or None,
             str(row.get("Target ChEMBL id") or "") or None, str(row.get("Evidence grade") or "unstated"),
             str(row.get("Measurement") or "") or None, str(row.get("Relation") or "") or None,
             num(row.get("Value")), str(row.get("Units") or "") or None, num(row.get("pChEMBL")),
             str(row.get("Verdict text") or "") or None,
             str(row.get("Assay (verbatim from ChEMBL)") or "") or None,
             str(row.get("Assay type") or "") or None, str(row.get("Assay ChEMBL id") or "") or None,
             str(row.get("Paper ChEMBL id") or "") or None, str(row.get("Journal") or "") or None,
             int(year) if year else None, str(row.get("ChEMBL validity flag") or "") or None,
             str(row.get("Depositor comment") or "") or None,
             int(num(row.get("Records in ChEMBL for this pair")) or 0) or None,
             reason is not None, reason, "ChEMBL v34 via connector", str(row.get("Date read") or "")),
        )
        written += 1
    return written


PK_COLUMNS = [
    ("molecule_class", "Molecule class"),
    ("oral_bioavailability", "Oral bioavailability (F)"),
    ("tmax", "Tmax"),
    ("food_effect", "Food effect"),
    ("protein_binding", "Plasma protein binding"),
    ("volume_distribution", "Volume of distribution"),
    ("metabolising_enzymes", "Metabolising enzymes (substrate, major/minor)"),
    ("enzyme_inhibition", "Enzyme inhibition"),
    ("enzyme_induction", "Enzyme induction"),
    ("active_metabolites", "Active metabolites"),
    ("prodrug_activation", "Prodrug and activating enzyme"),
    ("transporter_substrate", "Transporter substrate"),
    ("transporter_inhibitor", "Transporter inhibitor"),
    ("fe_unchanged", "fe (fraction excreted unchanged in urine)"),
    ("elimination_route", "Main route of elimination"),
    ("half_life", "Terminal half-life"),
    ("clearance", "Clearance"),
    ("fm_metabolised", "fm (1 - fe)"),
    ("fm_basis", "fm basis"),
    ("sources_used", "Sources used"),
    ("note", "Note"),
]


def load_pk_profiles(cur, names: Names) -> dict[str, int]:
    """Per-ingredient PK: what the label says, with the sentence it says it in."""
    counts = {"profiles": 0, "biologics": 0, "provenance": 0, "conflicts": 0}
    columns = ", ".join(c for c, _ in PK_COLUMNS)
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c, _ in PK_COLUMNS)
    placeholders = ", ".join(["%s"] * (len(PK_COLUMNS) + 4))

    for row in sheet(PK_BOOK, "PK pathways"):
        ing_id = names.find(row["Ingredient (WHO name)"], "PK pathways")
        if not ing_id:
            continue
        values = [str(row.get(header) or "") or None for _, header in PK_COLUMNS]
        filled = num(row.get("Fields filled"))
        cur.execute(
            f"""
            INSERT INTO ingredient_pk_profile (ingredient_id, {columns}, fields_filled, is_biologic, source)
            VALUES ({placeholders})
            ON CONFLICT (ingredient_id) DO UPDATE SET
                {updates}, fields_filled = EXCLUDED.fields_filled, source = EXCLUDED.source
            """,
            [ing_id, *values, int(filled) if filled else None, False, PK_BOOK],
        )
        counts["profiles"] += 1

    # Biologics have their own tab: no CYP, transporter or fe columns apply.
    for row in sheet(PK_BOOK, "Biologics"):
        ing_id = names.find(row["Ingredient"], "PK pathways (biologics)")
        if not ing_id:
            continue
        cur.execute(
            """
            INSERT INTO ingredient_pk_profile
                (ingredient_id, oral_bioavailability, tmax, volume_distribution, half_life,
                 clearance, elimination_route, note, is_biologic, source)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, TRUE, %s)
            ON CONFLICT (ingredient_id) DO UPDATE SET
                half_life = EXCLUDED.half_life, note = EXCLUDED.note, is_biologic = TRUE
            """,
            (ing_id, str(row.get("Oral bioavailability (F)") or "") or None,
             str(row.get("Tmax") or "") or None, str(row.get("Volume of distribution") or "") or None,
             str(row.get("Terminal half-life") or "") or None, str(row.get("Clearance") or "") or None,
             str(row.get("Main route of elimination") or "") or None,
             str(row.get("Note") or "") or None, PK_BOOK),
        )
        counts["biologics"] += 1

    cur.execute("DELETE FROM ingredient_pk_provenance")
    for row in sheet(PK_BOOK, "Provenance"):
        ing_id = names.find(row["Ingredient"], "PK provenance")
        quote = str(row.get("Verbatim quote from the source") or "").strip()
        if not ing_id or not quote:
            continue
        cur.execute(
            """
            INSERT INTO ingredient_pk_provenance
                (ingredient_id, field, value_recorded, source_quote, source_title, source_kind,
                 source_date, date_read, source_url)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (ing_id, str(row.get("Field") or "unnamed"), str(row.get("Value as recorded") or "") or None,
             quote, str(row.get("Source title") or "") or None, str(row.get("Source kind") or "") or None,
             str(row.get("Source date") or "") or None, str(row.get("Date read") or "") or None,
             str(row.get("Source URL") or "") or None),
        )
        counts["provenance"] += 1

    cur.execute("DELETE FROM ingredient_pk_conflicts")
    for row in sheet(PK_BOOK, "Conflicts"):
        ing_id = names.find(row["Ingredient"], "PK conflicts")
        if not ing_id:
            continue
        cur.execute(
            """
            INSERT INTO ingredient_pk_conflicts (ingredient_id, field, values_disagree, source_ids, sources)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (ing_id, str(row.get("Field") or "unnamed"), str(row.get("Values that disagree") or ""),
             str(row.get("Source ids") or "") or None, str(row.get("Sources") or "") or None),
        )
        counts["conflicts"] += 1
    return counts


def load_kinetic_constants(cur, names: Names) -> int:
    """Induction, time-dependent inhibition and Ki values read from papers."""
    cur.execute("DELETE FROM ingredient_kinetic_constants")
    written = 0

    for row in sheet(CONST_BOOK, "Induction constants"):
        ing_id = names.find(row["Ingredient"], "induction constants")
        if not ing_id:
            continue
        cur.execute(
            """
            INSERT INTO ingredient_kinetic_constants
                (ingredient_id, target_label, kind, parameter, value_as_printed, value_numeric, units,
                 second_parameter, second_value, second_units, test_system, source, doi, pmid,
                 source_url, date_read, note)
            VALUES (%s,%s,'induction',%s,%s,%s,%s,'EC50',%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (ing_id, str(row.get("Target") or "unnamed"), str(row.get("Parameter") or "Indmax"),
             str(row.get("Value as printed") or "") or None, num(row.get("Emax (derived, see note)")),
             str(row.get("Units") or "") or None, str(row.get("EC50 as printed") or "") or None,
             str(row.get("EC50 units") or "") or None, str(row.get("Assay and test system") or "") or None,
             str(row.get("Source") or ""), str(row.get("DOI") or "") or None,
             str(row.get("PMID") or "") or None, str(row.get("Page read at") or "") or None,
             str(row.get("Date read") or "") or None, str(row.get("Note") or "") or None),
        )
        written += 1

    for row in sheet(CONST_BOOK, "Time-dependent inhibition"):
        ing_id = names.find(row["Ingredient"], "time-dependent inhibition")
        if not ing_id:
            continue
        cur.execute(
            """
            INSERT INTO ingredient_kinetic_constants
                (ingredient_id, target_label, kind, parameter, value_as_printed, value_numeric, units,
                 second_parameter, second_value, second_units, test_system, source, source_url,
                 date_read, note)
            VALUES (%s,%s,'time_dependent_inhibition','KI',%s,%s,%s,'kinact',%s,%s,%s,%s,%s,%s,%s)
            """,
            (ing_id, str(row.get("Target") or "unnamed"), str(row.get("KI") or "") or None,
             num(row.get("KI")), str(row.get("KI units") or "") or None,
             str(row.get("kinact") or "") or None, str(row.get("kinact units") or "") or None,
             str(row.get("Test system") or "") or None,
             f"{row.get('Primary study the value came from') or ''} "
             f"(via {row.get('Where this row came from') or 'review'})".strip(),
             str(row.get("Page read at") or "") or None, str(row.get("Date read") or "") or None,
             str(row.get("Note") or "") or None),
        )
        written += 1

    for row in sheet(CONST_BOOK, "Literature inhibition"):
        ing_id = names.find(row["Ingredient"], "literature inhibition")
        if not ing_id:
            continue
        cur.execute(
            """
            INSERT INTO ingredient_kinetic_constants
                (ingredient_id, target_label, kind, parameter, value_as_printed, value_numeric, units,
                 test_system, derivation, source, doi, source_url, date_read, note)
            VALUES (%s,%s,'literature_inhibition',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (ing_id, str(row.get("Target") or "unnamed"), str(row.get("Parameter") or "Ki"),
             str(row.get("Value") or "") or None, num(row.get("Value")),
             str(row.get("Units") or "") or None, str(row.get("Test system") or "") or None,
             str(row.get("How the value was arrived at") or "") or None, str(row.get("Source") or ""),
             str(row.get("DOI") or "") or None, str(row.get("Page read at") or "") or None,
             str(row.get("Date read") or "") or None,
             str(row.get("Read this before using the value") or "") or None),
        )
        written += 1
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="count everything, write nothing")
    args = parser.parse_args()

    missing = [b for b in (CYP_BOOK, CONST_BOOK, PD_BOOK, PK_BOOK) if not (BOOK_DIR / b).is_file()]
    if missing:
        print(f"Workbook not found in {BOOK_DIR}: {', '.join(missing)}", file=sys.stderr)
        return 1

    with psycopg.connect(config.DATABASE_URL) as conn:
        with conn.cursor() as cur:
            names = Names(cur)
            upsert_refs(cur)
            pk = load_pk_mechanisms(cur, names)
            nti = load_nti(cur, names)
            prodrugs = load_prodrugs(cur, names)
            fe = load_fe(cur, names)
            fm = load_fm(cur, names)
            fg = load_fg(cur, names)
            strength = load_strength(cur, names)
            aucr = load_aucr(cur, names)
            pd_counts = load_targets_and_actions(cur, names)
            constants = load_constants(cur, names)
            pk_profiles = load_pk_profiles(cur, names)
            kinetic = load_kinetic_constants(cur, names)

        if args.dry_run:
            conn.rollback()
        else:
            conn.commit()

    print(f"{'WOULD WRITE (dry run)' if args.dry_run else 'WRITTEN'}:")
    print(f"  PK mechanisms   perpetrators {pk['perpetrators']}, substrates {pk['substrates']}, "
          f"transporters {pk['transporters']}")
    print(f"  NTI drugs       {nti}")
    print(f"  prodrugs        {prodrugs}")
    print(f"  fe excretion    {fe}")
    print(f"  fm by enzyme    {fm}")
    print(f"  Fg gut          {fg}")
    print(f"  IR strength     {strength}")
    print(f"  observed AUCR   {aucr}")
    print(f"  targets         {pd_counts['targets']}, target actions {pd_counts['actions']}")
    print(f"  measured constants {constants}")
    print(f"  PK profiles     {pk_profiles['profiles']} (+{pk_profiles['biologics']} biologics), "
          f"source quotes {pk_profiles['provenance']}, conflicts kept {pk_profiles['conflicts']}")
    print(f"  kinetic constants  {kinetic}  (induction, time-dependent inhibition, literature Ki)")

    seen = set()
    rows = [r for r in names.skipped if not (r[:2] in seen or seen.add(r[:2]))]
    SKIP_CSV.parent.mkdir(parents=True, exist_ok=True)
    with SKIP_CSV.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["sheet", "name_in_sheet", "why_it_was_not_loaded"])
        writer.writerows(sorted(rows))
    print(f"\n  names not loaded: {len(rows)} -> {SKIP_CSV}")
    print("  Nothing here is clinician reviewed (reviewed_by is NULL on every row).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
