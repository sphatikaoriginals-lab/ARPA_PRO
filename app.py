import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Literal

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import psycopg
from psycopg.types.json import Json
from google import genai
from google.genai import types

from importers.eka_client import sync_eka_search_to_db
from risk_score import score_audit
from salt_forms import merge_salt_duplicates, moiety_key

import config
import ruleset
from auth import current_user, router as auth_router
from db import close_pool, get_conn, healthy, open_pool
from logging_setup import configure_logging

load_dotenv()

configure_logging()
logger = logging.getLogger("arpa")

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
# Kept as a module-level name because scripts and importers read it. The value
# now comes from config, which refuses to fall back to a local database when
# ARPA_ENV=production.
DEFAULT_DB_URL = config.DATABASE_URL

@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Refuse to start a misconfigured production service (auth switched off,
    # development session secret, wildcard CORS...). Better a failed deploy
    # than a clinical API open to the internet.
    config.enforce()
    open_pool()
    try:
        yield
    finally:
        close_pool()


app = FastAPI(
    lifespan=lifespan,
    title="ARPA_Pro Drug Intelligence & Clinical Audit API",
    description=(
        "Indian medicine brand-to-composition lookup, NRCeS clinical safety, "
        "ICH M12 PK mechanisms, Scheife DDI evidence grading, NICE NG5 rules, "
        "ChEMBL 37 human protein targets & Reactome pathways, and Phase 6 "
        "clinical safety registries."
    ),
    version="2.2.0",
)

# The API authenticates by cookie, so a wildcard origin would hand it to any
# site the prescriber happens to visit. config.enforce() rejects "*" and an
# empty list in production.
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.ALLOWED_ORIGINS or ["http://localhost:8000"],
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)

app.include_router(auth_router)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/health", include_in_schema=False)
def health():
    """Liveness and database check. Deliberately cheap: /api/stats runs
    COUNT(*) over many tables and gets slower as the data grows, so it is the
    wrong thing for a load balancer to poll."""
    ok, detail = healthy()
    return JSONResponse(
        status_code=200 if ok else 503,
        content={"status": "ok" if ok else "degraded", "database": detail,
                 "environment": config.ENV},
    )

TOPICAL_FORM_KEYWORDS = (
    "gel", "cream", "ointment", "lotion", "shampoo", "powder",
    "paste", "foam", "liniment", "rub", "wash", "soap",
)
SENSORY_FORM_KEYWORDS = ("eye", "ear", "ophthalmic", "otic", "nasal")

SEVERITY_ORDER = {"Contraindicated": 1, "Major": 2, "Moderate": 3, "Minor": 4}
EVIDENCE_ORDER = {"High": 1, "Moderate": 2, "Low": 3, "Theoretical": 4}
NICE_SEV_ORDER = {"High": 1, "Moderate": 2, "Advisory": 3}

ACTIVATING_ACTIONS = {
    "AGONIST", "PARTIAL AGONIST", "ACTIVATOR", "OPENER",
    "POSITIVE ALLOSTERIC MODULATOR", "POSITIVE MODULATOR",
}
BLOCKING_ACTIONS = {
    "ANTAGONIST", "INHIBITOR", "BLOCKER", "INVERSE AGONIST",
    "NEGATIVE ALLOSTERIC MODULATOR", "NEGATIVE MODULATOR",
}

ALL_ORGAN_SYSTEMS = (
    "HEPATOTOXICITY",
    "NEPHROTOXICITY",
    "CARDIOTOXICITY",
    "NEUROTOXICITY",
    "HEMATOLOGICAL",
    "GASTROINTESTINAL",
    "PULMONARY",
    "REPRODUCTIVE",
)

ORGAN_RISK_ORDER = {
    "HIGH_ESTABLISHED": 1,
    "MODERATE_ESTABLISHED": 2,
    "CONDITIONAL_OR_DOSE_DEPENDENT": 3,
    "LOW_OR_RARE": 4,
}


def fmt_num(val) -> str | None:
    if val is None:
        return None
    return f"{float(val):g}"


def is_topical_dosage_form(dosage_form: str | None) -> bool:
    dform = (dosage_form or "").lower()
    return any(k in dform for k in TOPICAL_FORM_KEYWORDS)


# Table names cannot be passed as query parameters, so the three places that
# need one interpolate it into the SQL string. Today every caller passes a
# module-level constant, so there is no injection path -- this allow-list makes
# sure there can never become one, however the code is refactored later.
_KNOWN_TABLES: frozenset[str] = frozenset({
    # clinical rule tables
    "ddi_evidence_rules",
    "nice_review_rules",
    "ingredient_pk_mechanisms",
    "ingredient_target_actions",
    "ingredient_clinical_metadata",
    "ingredient_organ_toxicity",
    "ingredient_renal_thresholds",
    "ingredient_qt_serotonin_registry",
    "ingredient_pregnancy_risks",
    "allergy_classes",
    "allergy_cross_reactions",
    "atc_safety_cards",
    "atc_excipient_allergens",
    "ingredient_candidates",
    "hepatic_model_proteins",
    "hepatic_model_gates",
    # reference tables counted by /api/stats
    "biological_targets",
    "biological_pathways",
    "generic_clinical_profiles",
    "products",
    "ingredients",
    "brands",
    # India-specific, added by migration 0002
    "banned_fdc_combinations",
    # Quantitative PK reference data (migrations 0005, 0006).
    "ingredient_nti_status",
    "ingredient_prodrug_activation",
    "ingredient_excretion_fraction",
    "ingredient_metabolic_fraction",
    "ingredient_gut_availability",
    "perpetrator_effect_strength",
    "ddi_observed_aucr",
    "ingredient_target_constants",
})


def _safe_table(name: str) -> str:
    if name not in _KNOWN_TABLES:
        raise ValueError(f"{name!r} is not a known ARPA table; refusing to build SQL with it.")
    return name


def table_exists(cur: psycopg.Cursor, table_name: str) -> bool:
    cur.execute("SELECT to_regclass(%s) IS NOT NULL", (table_name,))
    row = cur.fetchone()
    return bool(row and row[0])


# Every clinical check reads its own table. A table that is missing or empty makes
# that check vanish without a trace — this is exactly how the QT/serotonin,
# kidney and pregnancy checks stayed silently switched off. The audit therefore
# reports what it could NOT check, so an incomplete result never looks clean.
CLINICAL_CHECK_TABLES: tuple[tuple[str, str], ...] = (
    ("ddi_evidence_rules", "Drug-drug interactions (Scheife / ICH M12)"),
    ("nice_review_rules", "NICE NG5 prescribing review"),
    ("ingredient_pk_mechanisms", "Enzyme & transporter (PK) pathways"),
    ("ingredient_target_actions", "Molecular targets & pathways"),
    ("ingredient_clinical_metadata", "NRCeS clinical profiles"),
    ("ingredient_organ_toxicity", "Organ toxicity profiles"),
    ("ingredient_renal_thresholds", "Kidney (eGFR) dose rules"),
    ("ingredient_qt_serotonin_registry", "QT prolongation & serotonin burden"),
    ("ingredient_pregnancy_risks", "Pregnancy & lactation risks"),
    ("allergy_classes", "Drug allergy classes"),
    ("atc_excipient_allergens", "Excipient and food allergens by ATC code"),
    ("ingredient_nti_status", "Narrow therapeutic index drugs"),
)


def clinical_coverage(cur: psycopg.Cursor) -> list[dict]:
    """Return the checks that cannot run, with the reason, so the caller can say so."""
    skipped: list[dict] = []
    for table, label in CLINICAL_CHECK_TABLES:
        if not table_exists(cur, table):
            skipped.append({"check": label, "table": table, "reason": "table missing from database"})
            continue
        cur.execute(f"SELECT EXISTS (SELECT 1 FROM {_safe_table(table)} LIMIT 1)")
        row = cur.fetchone()
        if not (row and row[0]):
            skipped.append({"check": label, "table": table, "reason": "no data loaded"})
    return skipped


def get_scientific_references_map(cur: psycopg.Cursor) -> dict[str, dict]:
    if not table_exists(cur, "scientific_references"):
        return {}
    cur.execute(
        """
        SELECT ref_code, title, organization, publication_year, category, citation_text, url
        FROM scientific_references
        ORDER BY ref_code
        """
    )
    return {
        r[0]: {
            "ref_code": r[0],
            "title": r[1],
            "organization": r[2],
            "publication_year": r[3],
            "category": r[4],
            "citation_text": r[5],
            "url": r[6],
        }
        for r in cur.fetchall()
    }


def get_entity_identifiers(cur: psycopg.Cursor, entity_type: str, entity_id: str) -> dict[str, list[str]]:
    cur.execute(
        """
        SELECT identifier_type, identifier_value::text
        FROM drug_identifiers
        WHERE entity_type = %s AND entity_id = %s
        ORDER BY identifier_type, identifier_value
        """,
        (entity_type, entity_id),
    )
    out: dict[str, list[str]] = {}
    for id_type, id_val in cur.fetchall():
        out.setdefault(id_type, []).append(id_val)
    return out


def get_moiety_equivalents(cur: psycopg.Cursor, ingredient_ids: list[str]) -> dict[str, list[str]]:
    """Map each ingredient to every ingredient row of the same active molecule (itself first).

    The catalogue stores salts as separate ingredients, but each safety registry is
    keyed on only one of them: the clopidogrel rules sit on "Clopidogrel" while most
    Indian brands contain "Clopidogrel bisulfate". Without this the rule exists and
    never fires.
    """
    if not ingredient_ids:
        return {}
    cur.execute("SELECT ingredient_id, generic_name::text FROM ingredients")
    names = dict(cur.fetchall())
    by_key: dict[str, list[str]] = {}
    for iid, name in names.items():
        by_key.setdefault(moiety_key(name), []).append(iid)
    out: dict[str, list[str]] = {}
    for iid in ingredient_ids:
        key = moiety_key(names.get(iid))
        siblings = sorted(
            (i for i in by_key.get(key, []) if i != iid),
            key=lambda i: ((names[i] or "").lower() != key, len(names[i] or ""), i),
        )
        out[iid] = [iid, *siblings]
    return out


def fetch_registry_rows(cur: psycopg.Cursor, sql: str, ingredient_ids: list[str]) -> list[tuple]:
    """Run a registry query whose first column is ingredient_id, across salt forms.

    An ingredient's own rows win; otherwise the rows of ONE sibling salt are used
    (never several, which would duplicate alerts). Rows come back relabelled with
    the prescribed ingredient's id, in the query's own order.
    """
    equivalents = get_moiety_equivalents(cur, ingredient_ids)
    cur.execute(sql, (sorted({e for eq in equivalents.values() for e in eq}),))
    rows = cur.fetchall()
    have = {r[0] for r in rows}
    targets: dict[str, list[str]] = {}
    for iid, eq in equivalents.items():
        source = next((e for e in eq if e in have), None)
        if source:
            targets.setdefault(source, []).append(iid)
    return [(iid, *r[1:]) for r in rows for iid in targets.get(r[0], [])]


def get_nti_ingredients(cur: psycopg.Cursor, ingredient_ids: list[str]) -> dict[str, dict]:
    """Narrow-therapeutic-index drugs, as medicines regulators list them.

    An NTI drug read off ingredient_pk_mechanisms alone is missed whenever it has
    no CYP or transporter row of its own: lithium, levothyroxine, digitoxin and
    vancomycin have none, yet a small change in their level matters most. This
    table is the regulators' own list, so it is read as well.
    """
    if not ingredient_ids or not table_exists(cur, "ingredient_nti_status"):
        return {}
    rows = fetch_registry_rows(
        cur,
        """
        SELECT ingredient_id, therapeutic_class, agencies_listing, agency_detail, source
        FROM ingredient_nti_status
        WHERE ingredient_id = ANY(%s)
        """,
        ingredient_ids,
    )
    return {
        r[0]: {
            "therapeutic_class": r[1],
            "agencies_listing": r[2],
            "agency_detail": r[3],
            "source": r[4],
            "reviewed": False,
        }
        for r in rows
    }


def get_pk_mechanisms_map(cur: psycopg.Cursor, ingredient_ids: list[str]) -> dict[str, list[dict]]:
    if not ingredient_ids or not table_exists(cur, "ingredient_pk_mechanisms"):
        return {}
    registry_rows = fetch_registry_rows(
        cur,
        """
        SELECT
            ingredient_id, pathway_type, pathway_name, role, potency_or_class,
            auc_change_band, is_regulatory_index, is_nti, clinical_note, ref_code
        FROM ingredient_pk_mechanisms
        WHERE ingredient_id = ANY(%s)
        ORDER BY is_nti DESC, pathway_type, pathway_name, role
        """,
        ingredient_ids,
    )
    out: dict[str, list[dict]] = {}
    for r in registry_rows:
        out.setdefault(r[0], []).append(
            {
                "pathway_type": r[1],
                "pathway_name": r[2],
                "role": r[3],
                "potency_or_class": r[4],
                "auc_change_band": r[5],
                "is_regulatory_index": bool(r[6]),
                "is_nti": bool(r[7]),
                "clinical_note": r[8],
                "ref_code": r[9],
            }
        )
    return out


def get_molecular_targets_map(cur: psycopg.Cursor, ingredient_ids: list[str]) -> dict[str, list[dict]]:
    """Fetch ChEMBL 37 targets, UniProt subunits, and Reactome pathways per ingredient."""
    if not ingredient_ids or not table_exists(cur, "ingredient_target_actions") or not table_exists(cur, "biological_targets"):
        return {}

    cur.execute(
        """
        SELECT
            a.ingredient_id, t.target_id, t.pref_name, t.target_type, t.target_class,
            t.organism, t.is_human, t.primary_uniprot_id, t.primary_gene_symbol, t.ec_number,
            a.action_type, a.mechanism_of_action, a.direct_interaction, a.disease_efficacy,
            a.molecule_chembl_id, a.match_method, a.ref_code
        FROM ingredient_target_actions a
        JOIN biological_targets t ON t.target_id = a.target_id
        WHERE a.ingredient_id = ANY(%s)
        ORDER BY t.is_human DESC, a.disease_efficacy DESC NULLS LAST, t.target_class, t.pref_name
        """,
        (ingredient_ids,),
    )
    action_rows = cur.fetchall()
    if not action_rows:
        return {}

    target_ids = sorted({r[1] for r in action_rows})

    components_by_target: dict[str, list[dict]] = {}
    if table_exists(cur, "target_protein_components"):
        cur.execute(
            """
            SELECT target_id, uniprot_accession, gene_symbol, protein_name, ec_number
            FROM target_protein_components
            WHERE target_id = ANY(%s)
            ORDER BY target_id, uniprot_accession
            """,
            (target_ids,),
        )
        for tid, acc, gene, pname, ec in cur.fetchall():
            components_by_target.setdefault(tid, []).append(
                {
                    "uniprot_accession": acc,
                    "gene_symbol": gene,
                    "protein_name": pname,
                    "ec_number": ec,
                }
            )

    pathways_by_target: dict[str, list[dict]] = {}
    if table_exists(cur, "target_pathways") and table_exists(cur, "biological_pathways"):
        cur.execute(
            """
            SELECT tp.target_id, bp.pathway_id, bp.pathway_name, bp.url, tp.uniprot_accession
            FROM target_pathways tp
            JOIN biological_pathways bp ON bp.pathway_id = tp.pathway_id
            WHERE tp.target_id = ANY(%s)
            ORDER BY bp.pathway_name
            """,
            (target_ids,),
        )
        for tid, pid, pname, purl, acc in cur.fetchall():
            pathways_by_target.setdefault(tid, []).append(
                {
                    "pathway_id": pid,
                    "pathway_name": pname,
                    "url": purl or f"https://reactome.org/content/detail/{pid}",
                    "uniprot_accession": acc,
                }
            )

    out: dict[str, list[dict]] = {}
    for (
        ing_id, tid, pref_name, ttype, tclass, org, is_human,
        p_uniprot, p_gene, ec_num, act_type, moa, direct, efficacy,
        mol_chembl, match_method, ref_code
    ) in action_rows:
        comps = components_by_target.get(tid, [])
        pws = pathways_by_target.get(tid, [])
        uniprot_ids = sorted({c["uniprot_accession"] for c in comps if c["uniprot_accession"]})
        if p_uniprot and p_uniprot not in uniprot_ids:
            uniprot_ids.insert(0, p_uniprot)
        gene_symbols = sorted({c["gene_symbol"] for c in comps if c["gene_symbol"]})
        if p_gene and p_gene not in gene_symbols:
            gene_symbols.insert(0, p_gene)

        out.setdefault(ing_id, []).append(
            {
                "target_id": tid,
                "target_name": pref_name,
                "target_type": ttype,
                "target_class": tclass,
                "organism": org,
                "is_human": bool(is_human),
                "primary_uniprot_id": p_uniprot,
                "primary_gene_symbol": p_gene,
                "uniprot_ids": uniprot_ids,
                "gene_symbols": gene_symbols,
                "ec_number": ec_num,
                "action_type": act_type,
                "mechanism_of_action": moa,
                "direct_interaction": direct,
                "disease_efficacy": efficacy,
                "molecule_chembl_id": mol_chembl,
                "match_method": match_method,
                "ref_code": ref_code,
                "reactome_pathways": pws,
            }
        )
    return out


# How hard a perpetrator pushes, and how exposed the victim is. Both come from
# the FDA's own words, not from a judgement of ours.
_PERPETRATOR_WEIGHT = {"strong": 3, "moderate": 2, "weak": 1, "clinical": 2}
_VICTIM_WEIGHT = {"sensitive": 3, "moderate_sensitive": 2, "clinical": 2}
# perpetrator weight + victim weight -> severity
_CROSSING_SEVERITY = {6: "Major", 5: "Major", 4: "Moderate", 3: "Moderate", 2: "Minor"}
_ESCALATE = {"Minor": "Moderate", "Moderate": "Major", "Major": "Major", "Contraindicated": "Contraindicated"}


def _names_same_enzyme(pathway: str, enzyme_text: str) -> bool:
    """Does this free-text enzyme list name the pathway? CYP3A also means CYP3A4.

    Matched on whole names only: CYP2C19 must not be read as naming CYP2C1.
    """
    names = set(re.findall(r"CYP[0-9]+[A-Z]+[0-9]*|P-gp|UGT[0-9A-Z]*", (enzyme_text or "").upper()))
    target = pathway.upper()
    return any(n == target or n.startswith(target) or target.startswith(n) for n in names)


def get_prodrug_map(cur: psycopg.Cursor, ingredient_ids: list[str]) -> dict[str, dict]:
    """Prodrugs and the enzyme that switches them on."""
    if not ingredient_ids or not table_exists(cur, "ingredient_prodrug_activation"):
        return {}
    rows = fetch_registry_rows(
        cur,
        """
        SELECT ingredient_id, active_metabolite, activating_enzyme, source
        FROM ingredient_prodrug_activation
        WHERE ingredient_id = ANY(%s)
        """,
        ingredient_ids,
    )
    return {r[0]: {"active_metabolite": r[1], "activating_enzyme": r[2], "source": r[3]} for r in rows}


def find_pathway_crossings(
    unique_ingredients: dict, ddi_alerts: list[dict], prodrugs: dict[str, dict] | None = None
) -> list[dict]:
    """Cross the enzyme and transporter rows of the prescribed drugs.

    ARPA held both halves of a textbook interaction without ever putting them
    together: that clarithromycin is a strong CYP3A inhibitor, and that
    simvastatin is a sensitive CYP3A substrate. A pairwise rule had to be
    written by hand for each such pair, so any pair nobody had written up was
    reported as "no rule matched".

    This crosses them: for every pathway, each drug that blocks or induces it is
    matched against each OTHER drug that pathway carries or clears. The result
    is a mechanism, not a citation for that specific pair -- it is marked
    `mechanistic` and says so, and where a written rule already covers the pair
    it is marked `covered_by_rule` so it is not counted twice.
    """
    by_pathway: dict[str, dict[str, list]] = {}
    for u in unique_ingredients.values():
        for m in u.get("pk_mechanisms") or []:
            bucket = by_pathway.setdefault(m["pathway_name"], {"perp": [], "victim": []})
            side = "victim" if m["role"] == "substrate" else "perp"
            bucket[side].append((u, m))

    ruled_pairs = {
        frozenset((d["drug_a"].lower(), d["drug_b"].lower())) for d in ddi_alerts
    }

    crossings: list[dict] = []
    for pathway, sides in sorted(by_pathway.items()):
        for perp_u, perp_m in sides["perp"]:
            for victim_u, victim_m in sides["victim"]:
                if perp_u["ingredient_id"] == victim_u["ingredient_id"]:
                    continue
                weight = (
                    _PERPETRATOR_WEIGHT.get(perp_m["potency_or_class"], 1)
                    + _VICTIM_WEIGHT.get(victim_m["potency_or_class"], 2)
                )
                severity = _CROSSING_SEVERITY.get(weight, "Minor")
                if victim_u["is_nti"]:
                    # A small exposure change matters most in a drug with a
                    # narrow therapeutic index.
                    severity = _ESCALATE[severity]
                blocks = perp_m["role"] == "inhibitor"

                # A prodrug runs the other way round. Clopidogrel needs CYP2C19 to
                # become active, so blocking that enzyme gives LESS effect, not
                # more -- reading it as "exposure rises" would be exactly wrong.
                prodrug = (prodrugs or {}).get(victim_u["ingredient_id"])
                activated_here = victim_m["potency_or_class"] == "prodrug" or bool(
                    prodrug and _names_same_enzyme(pathway, prodrug["activating_enzyme"])
                )
                if activated_here:
                    metabolite = (prodrug or {}).get("active_metabolite") or "its active form"
                    effect = (
                        f"{victim_u['generic_name']} is a prodrug that {pathway} switches on. "
                        + (
                            f"{perp_u['generic_name']} blocks {pathway}, so LESS {metabolite} is formed "
                            f"and {victim_u['generic_name']} may not work."
                            if blocks
                            else f"{perp_u['generic_name']} induces {pathway}, so MORE {metabolite} is "
                            f"formed, with a stronger effect than intended."
                        )
                    )
                    direction = "effect_down" if blocks else "effect_up"
                else:
                    effect = (
                        f"{victim_u['generic_name']} exposure is expected to RISE: "
                        f"{perp_u['generic_name']} blocks {pathway}, which clears or carries it."
                        if blocks
                        else f"{victim_u['generic_name']} exposure is expected to FALL, with loss of effect: "
                        f"{perp_u['generic_name']} induces {pathway}, which clears or carries it."
                    )
                    direction = "exposure_up" if blocks else "exposure_down"
                crossings.append(
                    {
                        "pathway": pathway,
                        "pathway_type": perp_m["pathway_type"],
                        "perpetrator": perp_u["generic_name"],
                        "perpetrator_id": perp_u["ingredient_id"],
                        "perpetrator_role": perp_m["role"],
                        "perpetrator_verb": "blocks" if blocks else "induces",
                        "perpetrator_strength": perp_m["potency_or_class"],
                        "victim": victim_u["generic_name"],
                        "victim_id": victim_u["ingredient_id"],
                        "victim_class": victim_m["potency_or_class"],
                        "victim_is_nti": victim_u["is_nti"],
                        "direction": direction,
                        "victim_is_prodrug": activated_here,
                        "severity": severity,
                        "evidence_grade": "High",
                        "evidence_basis": (
                            "Mechanism, not a study of this pair: both sides are the FDA's own "
                            "classification of each drug. "
                            f"{perp_m.get('clinical_note') or ''} {victim_m.get('clinical_note') or ''}"
                        ).strip(),
                        "expected_effect": effect,
                        "clinical_management": (
                            "Check whether a written rule or the label covers this pair; consider a "
                            + ("drug that does not need this enzyme to be activated, or check response."
                               if activated_here else
                               "drug that does not use this pathway, a dose change, or closer monitoring")
                            + (" Drug levels matter here: this is a narrow therapeutic index drug."
                               if victim_u["is_nti"] else "")
                        ).strip(),
                        "mechanistic": True,
                        "covered_by_rule": frozenset(
                            (perp_u["generic_name"].lower(), victim_u["generic_name"].lower())
                        ) in ruled_pairs,
                        "ref_code": perp_m.get("ref_code") or victim_m.get("ref_code"),
                    }
                )
    order = {"Contraindicated": 0, "Major": 1, "Moderate": 2, "Minor": 3}
    crossings.sort(key=lambda c: (order.get(c["severity"], 9), c["pathway"], c["victim"]))
    return crossings


def shared_pathway_load(unique_ingredients: dict) -> list[dict]:
    """Enzymes and transporters that more than one of these drugs depends on.

    This is the molecular picture rather than the exposure one: who else is
    standing on the same pathway, whatever the direction.
    """
    buckets: dict[str, dict] = {}
    for u in unique_ingredients.values():
        for m in u.get("pk_mechanisms") or []:
            b = buckets.setdefault(
                m["pathway_name"], {"pathway": m["pathway_name"], "pathway_type": m["pathway_type"], "drugs": {}}
            )
            b["drugs"].setdefault(
                u["generic_name"],
                {"generic_name": u["generic_name"], "roles": [], "is_nti": u["is_nti"]},
            )["roles"].append(f"{m['role']} ({m['potency_or_class']})")
    out = []
    for b in buckets.values():
        if len(b["drugs"]) < 2:
            continue
        drugs = sorted(b["drugs"].values(), key=lambda d: d["generic_name"])
        roles = {r.split(" ")[0] for d in drugs for r in d["roles"]}
        out.append(
            {
                "pathway": b["pathway"],
                "pathway_type": b["pathway_type"],
                "drug_count": len(drugs),
                "drugs": drugs,
                "has_opposing_roles": len(roles & {"inhibitor", "inducer"}) > 0 and "substrate" in roles,
                "roles": sorted(roles),
            }
        )
    out.sort(key=lambda x: (-x["drug_count"], x["pathway"]))
    return out


def get_pk_profiles(cur: psycopg.Cursor, ingredient_ids: list[str]) -> dict[str, dict]:
    """What each drug's label says about how the body handles it."""
    if not ingredient_ids or not table_exists(cur, "ingredient_pk_profile"):
        return {}
    rows = fetch_registry_rows(
        cur,
        """
        SELECT ingredient_id, oral_bioavailability, tmax, food_effect, protein_binding,
               metabolising_enzymes, enzyme_inhibition, enzyme_induction, transporter_substrate,
               transporter_inhibitor, fe_unchanged, elimination_route, half_life, clearance,
               active_metabolites, prodrug_activation, is_biologic
        FROM ingredient_pk_profile
        WHERE ingredient_id = ANY(%s)
        """,
        ingredient_ids,
    )
    keys = [
        "oral_bioavailability", "tmax", "food_effect", "protein_binding", "metabolising_enzymes",
        "enzyme_inhibition", "enzyme_induction", "transporter_substrate", "transporter_inhibitor",
        "fe_unchanged", "elimination_route", "half_life", "clearance", "active_metabolites",
        "prodrug_activation",
    ]
    out = {}
    for r in rows:
        profile = {k: r[i + 1] for i, k in enumerate(keys)}
        profile["is_biologic"] = bool(r[16])
        profile["reviewed"] = False
        out[r[0]] = profile
    return out


def compute_shared_targets_and_pathways(
    unique_ingredients: dict[str, dict],
) -> tuple[list[dict], list[dict]]:
    """Detect human targets hit by 2+ drugs and Reactome pathways where 2+ drugs converge."""
    target_buckets: dict[str, dict] = {}
    pathway_buckets: dict[str, dict] = {}

    for u in unique_ingredients.values():
        ing_id = u["ingredient_id"]
        ing_name = u["generic_name"]
        brands = sorted(set(u["brands"]))

        for t in u.get("molecular_targets") or []:
            if not t.get("is_human"):
                continue

            tid = t["target_id"]
            tb = target_buckets.setdefault(
                tid,
                {
                    "target_id": tid,
                    "target_name": t["target_name"],
                    "target_class": t["target_class"],
                    "primary_uniprot_id": t["primary_uniprot_id"],
                    "primary_gene_symbol": t["primary_gene_symbol"],
                    "uniprot_ids": t["uniprot_ids"],
                    "drugs_map": {},
                },
            )
            tb["drugs_map"][ing_id] = {
                "ingredient_id": ing_id,
                "generic_name": ing_name,
                "brands": brands,
                "action_type": t["action_type"],
                "mechanism_of_action": t["mechanism_of_action"],
            }

            for pw in t.get("reactome_pathways") or []:
                pid = pw["pathway_id"]
                pb = pathway_buckets.setdefault(
                    pid,
                    {
                        "pathway_id": pid,
                        "pathway_name": pw["pathway_name"],
                        "url": pw["url"],
                        "contributors": {},
                    },
                )
                contrib = pb["contributors"].setdefault(
                    ing_id,
                    {
                        "ingredient_id": ing_id,
                        "generic_name": ing_name,
                        "brands": brands,
                        "targets": [],
                    },
                )
                t_summary = {
                    "target_id": tid,
                    "target_name": t["target_name"],
                    "target_class": t["target_class"],
                    "gene_symbol": t["primary_gene_symbol"],
                    "uniprot_id": t["primary_uniprot_id"],
                    "action_type": t["action_type"],
                }
                if t_summary not in contrib["targets"]:
                    contrib["targets"].append(t_summary)

    shared_targets: list[dict] = []
    for tb in target_buckets.values():
        if len(tb["drugs_map"]) < 2:
            continue
        drugs_list = list(tb["drugs_map"].values())
        actions = {d["action_type"].upper() for d in drugs_list}
        has_act = bool(actions & ACTIVATING_ACTIONS)
        has_blk = bool(actions & BLOCKING_ACTIONS)
        pattern = (
            "Opposing / Antagonistic Target Modulation"
            if (has_act and has_blk)
            else "Convergent / Additive Target Modulation"
        )
        shared_targets.append(
            {
                "target_id": tb["target_id"],
                "target_name": tb["target_name"],
                "target_class": tb["target_class"],
                "primary_uniprot_id": tb["primary_uniprot_id"],
                "primary_gene_symbol": tb["primary_gene_symbol"],
                "uniprot_ids": tb["uniprot_ids"],
                "interaction_pattern": pattern,
                "drug_count": len(drugs_list),
                "drugs": sorted(drugs_list, key=lambda x: x["generic_name"]),
            }
        )
    shared_targets.sort(key=lambda x: (-x["drug_count"], x["target_name"]))

    shared_pathways: list[dict] = []
    for pb in pathway_buckets.values():
        if len(pb["contributors"]) < 2:
            continue
        contrib_list = sorted(pb["contributors"].values(), key=lambda x: x["generic_name"])
        shared_pathways.append(
            {
                "pathway_id": pb["pathway_id"],
                "pathway_name": pb["pathway_name"],
                "url": pb["url"],
                "drug_count": len(contrib_list),
                "drugs": contrib_list,
            }
        )
    shared_pathways.sort(key=lambda x: (-x["drug_count"], x["pathway_name"]))
    return shared_targets, shared_pathways


def get_ingredient_clinical_map(cur: psycopg.Cursor, ingredient_ids: list[str]) -> dict[str, dict]:
    if not ingredient_ids or not table_exists(cur, "ingredient_clinical_metadata"):
        return {}
    cur.execute(
        """
        SELECT
            ingredient_id, substance_description, toxicity, therapeutic_role, indication,
            contraindication, drug_interactions, drug_classification, regulatory_source,
            smiles, iupac_name, source, last_updated_on
        FROM ingredient_clinical_metadata
        WHERE ingredient_id = ANY(%s)
        ORDER BY updated_at DESC
        """,
        (ingredient_ids,),
    )
    out: dict[str, dict] = {}
    for row in cur.fetchall():
        if row[0] in out:
            continue
        out[row[0]] = {
            "substance_description": row[1],
            "toxicity": row[2],
            "therapeutic_role": row[3],
            "indication": row[4],
            "contraindication": row[5],
            "drug_interactions": row[6],
            "drug_classification": row[7],
            "regulatory_source": row[8],
            "smiles": row[9],
            "iupac_name": row[10],
            "source": row[11],
            "last_updated_on": row[12],
        }
    return out


def get_generic_clinical_profile(
    cur: psycopg.Cursor,
    nrces_generic_id: str | None,
    ingredient_ids: list[str],
) -> dict | None:
    if not table_exists(cur, "generic_clinical_profiles"):
        return None
    row = None
    if nrces_generic_id:
        cur.execute(
            """
            SELECT
                nrces_generic_id, generic_name, is_combination, therapeutic_role,
                indication, contraindication, drug_interactions, drug_classification,
                regulatory_source, source, last_updated_on
            FROM generic_clinical_profiles
            WHERE nrces_generic_id = %s
            LIMIT 1
            """,
            (nrces_generic_id,),
        )
        row = cur.fetchone()

    if not row and ingredient_ids:
        cur.execute(
            """
            SELECT
                nrces_generic_id, generic_name, is_combination, therapeutic_role,
                indication, contraindication, drug_interactions, drug_classification,
                regulatory_source, source, last_updated_on
            FROM generic_clinical_profiles
            WHERE ingredient_ids @> %s::text[]
              AND ingredient_ids <@ %s::text[]
              AND (
                  indication IS NOT NULL
                  OR contraindication IS NOT NULL
                  OR drug_interactions IS NOT NULL
                  OR therapeutic_role IS NOT NULL
              )
            ORDER BY
                (indication IS NOT NULL)::int
                + (contraindication IS NOT NULL)::int
                + (drug_interactions IS NOT NULL)::int DESC,
                updated_at DESC
            LIMIT 1
            """,
            (ingredient_ids, ingredient_ids),
        )
        row = cur.fetchone()

    if not row:
        return None
    return {
        "nrces_generic_id": row[0],
        "generic_name": row[1],
        "is_combination": bool(row[2]),
        "therapeutic_role": row[3],
        "indication": row[4],
        "contraindication": row[5],
        "drug_interactions": row[6],
        "drug_classification": row[7],
        "regulatory_source": row[8],
        "source": row[9],
        "last_updated_on": row[10],
    }


def _append_dedup_note(bucket: list[dict], label: str, text: str | None, source: str | None) -> None:
    if not text:
        return
    norm = re.sub(r"\s+", " ", text.strip().lower())
    for item in bucket:
        existing_norm = re.sub(r"\s+", " ", item["text"].strip().lower())
        if norm == existing_norm or norm in existing_norm:
            return
        if existing_norm in norm:
            item["text"] = text.strip()
            item["label"] = label
            return
    bucket.append({"label": label, "text": text.strip(), "source": source or "NRCeS_CDCI"})


def _append_dedup_tags(bucket: list[str], raw: str | None) -> None:
    if not raw:
        return
    for part in re.split(r"[;\n]+", raw):
        clean = part.strip()
        if clean and clean.lower() not in {x.lower() for x in bucket}:
            bucket.append(clean)


def build_clinical_summary(composition: list[dict], generic_profile: dict | None) -> dict:
    indications: list[dict] = []
    contraindications: list[dict] = []
    drug_interactions: list[dict] = []
    toxicity: list[dict] = []
    descriptions: list[dict] = []
    therapeutic_roles: list[str] = []
    drug_classifications: list[str] = []
    regulatory_sources: list[str] = []

    if generic_profile:
        g_label = "Combination Profile" if generic_profile.get("is_combination") else "Generic Profile"
        g_src = generic_profile.get("source")
        _append_dedup_note(indications, g_label, generic_profile.get("indication"), g_src)
        _append_dedup_note(contraindications, g_label, generic_profile.get("contraindication"), g_src)
        _append_dedup_note(drug_interactions, g_label, generic_profile.get("drug_interactions"), g_src)
        _append_dedup_tags(therapeutic_roles, generic_profile.get("therapeutic_role"))
        _append_dedup_tags(drug_classifications, generic_profile.get("drug_classification"))
        _append_dedup_tags(regulatory_sources, generic_profile.get("regulatory_source"))

    for comp in composition:
        clin = comp.get("clinical")
        if not clin:
            continue
        ing_label, c_src = comp["generic_name"], clin.get("source")
        _append_dedup_note(indications, ing_label, clin.get("indication"), c_src)
        _append_dedup_note(contraindications, ing_label, clin.get("contraindication"), c_src)
        _append_dedup_note(drug_interactions, ing_label, clin.get("drug_interactions"), c_src)
        _append_dedup_note(toxicity, ing_label, clin.get("toxicity"), c_src)
        _append_dedup_note(descriptions, ing_label, clin.get("substance_description"), c_src)
        _append_dedup_tags(therapeutic_roles, clin.get("therapeutic_role"))
        _append_dedup_tags(drug_classifications, clin.get("drug_classification"))
        _append_dedup_tags(regulatory_sources, clin.get("regulatory_source"))

    has_data = any((
        indications, contraindications, drug_interactions, toxicity,
        descriptions, therapeutic_roles, drug_classifications,
    ))
    return {
        "has_clinical_data": has_data,
        "generic_profile": generic_profile,
        "indications": indications,
        "contraindications": contraindications,
        "drug_interactions": drug_interactions,
        "toxicity": toxicity,
        "descriptions": descriptions,
        "therapeutic_roles": therapeutic_roles,
        "drug_classifications": drug_classifications,
        "regulatory_sources": regulatory_sources,
    }


def get_product_composition(cur: psycopg.Cursor, product_id: str, dosage_form: str = "") -> list[dict]:
    dform = (dosage_form or "").lower()
    if is_topical_dosage_form(dform):
        route_mode = "topical"
    elif any(k in dform for k in SENSORY_FORM_KEYWORDS):
        route_mode = "sensory"
    else:
        route_mode = "systemic"

    cur.execute(
        """
        SELECT
            i.ingredient_id, i.generic_name::text, pi.strength_value, pi.strength_unit,
            pi.basis, i.molecular_formula, i.molecular_weight,
            COALESCE(
                (
                    SELECT di.identifier_value::text
                    FROM drug_identifiers di
                    WHERE di.entity_type = 'ingredient'
                      AND di.entity_id = i.ingredient_id
                      AND di.identifier_type = 'ATC'
                    ORDER BY
                        CASE
                            WHEN %(route_mode)s = 'topical' AND (LEFT(di.identifier_value::text, 1) = 'D' OR LEFT(di.identifier_value::text, 3) = 'M02') THEN 0
                            WHEN %(route_mode)s = 'sensory' AND LEFT(di.identifier_value::text, 1) IN ('S', 'R') THEN 0
                            WHEN %(route_mode)s = 'systemic' AND NOT (LEFT(di.identifier_value::text, 1) IN ('D', 'S') OR LEFT(di.identifier_value::text, 3) = 'M02') THEN 0
                            ELSE 1
                        END,
                        di.identifier_value
                    LIMIT 1
                ),
                i.atc_code
            ) AS primary_atc
        FROM product_ingredients pi
        JOIN ingredients i ON i.ingredient_id = pi.ingredient_id
        WHERE pi.product_id = %(pid)s AND pi.is_active = TRUE
        ORDER BY pi.strength_value DESC, i.generic_name;
        """,
        {"pid": product_id, "route_mode": route_mode},
    )
    rows = cur.fetchall()
    ing_ids = [r[0] for r in rows]
    clinical_map = get_ingredient_clinical_map(cur, ing_ids)
    pk_map = get_pk_mechanisms_map(cur, ing_ids)
    nti_map = get_nti_ingredients(cur, ing_ids)
    targets_map = get_molecular_targets_map(cur, ing_ids)

    results = []
    for ing_id, generic, val, unit, basis, mol_formula, mol_weight, atc_code in rows:
        atc_class = None
        if atc_code:
            cur.execute("SELECT atc_name::text FROM who_atc_codes WHERE atc_code = LEFT(%s, 5)", (atc_code,))
            res = cur.fetchone()
            atc_class = res[0] if res else None

        ids = get_entity_identifiers(cur, "ingredient", ing_id)
        pks = pk_map.get(ing_id, [])
        val_str = fmt_num(val)
        strength_display = f"{val_str} {unit or ''}".strip() if val_str is not None else "—"

        results.append(
            {
                "ingredient_id": ing_id,
                "generic_name": generic,
                "strength_value": val_str,
                "strength_numeric": float(val) if val is not None else None,
                "strength_unit": unit,
                "strength_display": strength_display,
                "basis": basis,
                "molecular_formula": mol_formula,
                "molecular_weight": fmt_num(mol_weight),
                "atc_code": atc_code,
                "atc_class": atc_class,
                "cas_number": ids.get("CAS", [None])[0],
                "unii": ids.get("UNII", [None])[0],
                "snomed_in": ids.get("SNOMED_IN", [None])[0],
                "chembl_id": ids.get("CHEMBL_ID", [None])[0],
                "is_nti": any(m["is_nti"] for m in pks) or ing_id in nti_map,
                "nti_status": nti_map.get(ing_id),
                "pk_mechanisms": pks,
                "molecular_targets": targets_map.get(ing_id, []),
                "clinical": clinical_map.get(ing_id),
                "merged_salt_forms": [],
            }
        )
    # Catalogues often list a base molecule and its salt as two ingredients of the
    # same product; they are one active moiety (see salt_forms.py).
    return merge_salt_duplicates(results)


def get_product_detail(cur: psycopg.Cursor, product_id: str, match_score: float = 1.0) -> dict | None:
    cur.execute(
        """
        SELECT
            p.product_id, p.brand_name::text, COALESCE(p.manufacturer, 'Unknown'),
            COALESCE(p.dosage_form, p.product_type, 'Unknown'), p.pack_size,
            COALESCE(p.market_status, 'Active'), f.route,
            COALESCE(f.release_type, 'Standard'), f.coating
        FROM drug_products p
        LEFT JOIN LATERAL (
            SELECT route, release_type, coating
            FROM drug_formulations df
            WHERE df.product_id = p.product_id
            ORDER BY df.formulation_id
            LIMIT 1
        ) f ON TRUE
        WHERE p.product_id = %s;
        """,
        (product_id,),
    )
    row = cur.fetchone()
    if not row:
        return None

    pid, bname, mfr, dform, pack_size, status, route, rel, coating = row
    prod_ids = get_entity_identifiers(cur, "product", pid)
    nrces_gen_id = prod_ids.get("NRCES_GENERIC_ID", [None])[0]
    composition = get_product_composition(cur, pid, dform)
    generic_profile = get_generic_clinical_profile(cur, nrces_gen_id, [c["ingredient_id"] for c in composition])
    clinical_summary = build_clinical_summary(composition, generic_profile)

    return {
        "product_id": pid,
        "brand_name": bname,
        "manufacturer": mfr,
        "dosage_form": dform,
        "is_systemic": not is_topical_dosage_form(dform),
        "pack_size": pack_size,
        "market_status": status,
        "route": route,
        "release_type": rel,
        "coating": coating,
        "match_score": round(float(match_score), 2),
        "identifiers": {
            "snomed_in": prod_ids.get("SNOMED_IN", [None])[0],
            "eka_id": prod_ids.get("EKA_ID", [None])[0],
            "nrces_generic_id": nrces_gen_id,
        },
        "composition": composition,
        "clinical_summary": clinical_summary,
    }


def find_brand_candidates(cur: psycopg.Cursor, query: str, limit: int = 12) -> list[dict]:
    cur.execute(
        """
        WITH matches AS (
            SELECT
                p.product_id,
                GREATEST(
                    similarity(LOWER(p.brand_name::text), LOWER(%(q)s)),
                    CASE
                        WHEN LOWER(p.brand_name::text) = LOWER(%(q)s) THEN 1.00
                        WHEN LOWER(p.brand_name::text) LIKE LOWER(%(prefix)s) THEN 0.92
                        WHEN LOWER(p.brand_name::text) LIKE LOWER(%(like)s) THEN 0.85
                        ELSE 0
                    END
                ) AS score
            FROM drug_products p
            WHERE LOWER(p.brand_name::text) %% LOWER(%(q)s)
               OR LOWER(p.brand_name::text) LIKE LOWER(%(like)s)

            UNION ALL

            SELECT
                s.entity_id AS product_id,
                GREATEST(
                    similarity(LOWER(s.synonym::text), LOWER(%(q)s)),
                    CASE
                        WHEN LOWER(s.synonym::text) = LOWER(%(q)s) THEN 0.98
                        WHEN LOWER(s.synonym::text) LIKE LOWER(%(prefix)s) THEN 0.90
                        WHEN LOWER(s.synonym::text) LIKE LOWER(%(like)s) THEN 0.84
                        ELSE 0
                    END
                ) AS score
            FROM drug_synonyms s
            WHERE s.entity_type = 'product'
              AND (LOWER(s.synonym::text) %% LOWER(%(q)s)
                   OR LOWER(s.synonym::text) LIKE LOWER(%(like)s))
        ),
        ranked AS (
            SELECT product_id, MAX(score) AS best_score
            FROM matches
            GROUP BY product_id
        )
        SELECT
            p.product_id, p.brand_name::text, COALESCE(p.manufacturer, 'Unknown'),
            COALESCE(p.dosage_form, p.product_type, 'Unknown'), r.best_score,
            EXISTS (
                SELECT 1 FROM product_ingredients pi
                WHERE pi.product_id = p.product_id AND pi.is_active = TRUE
            ) AS has_comp
        FROM ranked r
        JOIN drug_products p ON p.product_id = r.product_id
        ORDER BY
            has_comp DESC,
            r.best_score DESC,
            ABS(LENGTH(p.brand_name::text) - LENGTH(%(q)s)) ASC,
            p.brand_name ASC
        LIMIT %(limit)s;
        """,
        {"q": query, "prefix": f"{query}%", "like": f"%{query}%", "limit": limit},
    )
    return [
        {
            "product_id": r[0],
            "brand_name": r[1],
            "manufacturer": r[2],
            "dosage_form": r[3],
            "match_score": round(float(r[4]), 2),
        }
        for r in cur.fetchall()
    ]


def resolve_direct_ingredient(
    cur: psycopg.Cursor, query: str, ingredient_id: str | None = None
) -> dict | None:
    """Fallback resolver when a clinician enters a raw molecule name instead of a brand.

    With `ingredient_id` it loads exactly that molecule; without it the name is
    matched fuzzily, which is only suitable for offering suggestions.
    """
    cur.execute(
        """
        SELECT
            i.ingredient_id, i.generic_name::text, i.molecular_formula, i.molecular_weight,
            COALESCE(
                (
                    SELECT di.identifier_value::text
                    FROM drug_identifiers di
                    WHERE di.entity_type = 'ingredient'
                      AND di.entity_id = i.ingredient_id
                      AND di.identifier_type = 'ATC'
                    ORDER BY
                        CASE WHEN LEFT(di.identifier_value::text, 1) IN ('D', 'S') OR LEFT(di.identifier_value::text, 3) = 'M02' THEN 1 ELSE 0 END,
                        di.identifier_value
                    LIMIT 1
                ),
                i.atc_code
            ) AS primary_atc
        FROM ingredients i
        WHERE CASE
            WHEN %s::text IS NOT NULL THEN i.ingredient_id = %s
            ELSE LOWER(i.generic_name::text) = LOWER(%s)
              OR similarity(LOWER(i.generic_name::text), LOWER(%s)) >= 0.72
        END
        ORDER BY
            (LOWER(i.generic_name::text) = LOWER(%s)) DESC,
            similarity(LOWER(i.generic_name::text), LOWER(%s)) DESC
        LIMIT 1
        """,
        (ingredient_id, ingredient_id, query, query, query, query),
    )
    row = cur.fetchone()
    if not row:
        return None

    ing_id, generic, mol_formula, mol_weight, atc_code = row
    atc_class = None
    if atc_code:
        cur.execute("SELECT atc_name::text FROM who_atc_codes WHERE atc_code = LEFT(%s, 5)", (atc_code,))
        res = cur.fetchone()
        atc_class = res[0] if res else None

    pk_map = get_pk_mechanisms_map(cur, [ing_id])
    nti_map = get_nti_ingredients(cur, [ing_id])
    clin_map = get_ingredient_clinical_map(cur, [ing_id])
    targets_map = get_molecular_targets_map(cur, [ing_id])
    pks = pk_map.get(ing_id, [])

    comp_item = {
        "ingredient_id": ing_id,
        "generic_name": generic,
        "strength_value": None,
        "strength_numeric": None,
        "strength_unit": None,
        "strength_display": "Generic Molecule",
        "basis": None,
        "molecular_formula": mol_formula,
        "molecular_weight": fmt_num(mol_weight),
        "atc_code": atc_code,
        "atc_class": atc_class,
        "is_nti": any(m["is_nti"] for m in pks) or ing_id in nti_map,
        "nti_status": nti_map.get(ing_id),
        "pk_mechanisms": pks,
        "molecular_targets": targets_map.get(ing_id, []),
        "clinical": clin_map.get(ing_id),
    }
    generic_profile = get_generic_clinical_profile(cur, None, [ing_id])
    return {
        "product_id": None,
        "brand_name": f"{generic} (Generic Input)",
        "manufacturer": "Generic Molecule",
        "dosage_form": "Systemic (Assumed)",
        "is_systemic": True,
        "match_score": 1.0,
        "composition": [comp_item],
        "clinical_summary": build_clinical_summary([comp_item], generic_profile),
    }


_DOSE_TOKEN = re.compile(r"^\d+(?:\.\d+)?(?:mg|mcg|g|ml|iu|units?|%)?$")
_FORM_TOKENS = frozenset({
    "mg", "mcg", "g", "ml", "iu", "tab", "tabs", "tablet", "tablets", "cap", "caps",
    "capsule", "capsules", "inj", "injection", "syr", "syrup", "susp", "suspension",
})


def _norm_name(text: str | None) -> str:
    """Lowercase, with every run of punctuation/space as one space ("Zerodol-SP" = "zerodol sp")."""
    return re.sub(r"[^a-z0-9.%]+", " ", (text or "").lower()).strip()


def _strip_dose(text: str) -> str:
    words = (text or "").lower().split()
    while len(words) > 1 and (words[-1] in _FORM_TOKENS or _DOSE_TOKEN.match(words[-1])):
        words.pop()
    return " ".join(words)


def resolve_generic_exact(cur: psycopg.Cursor, query: str) -> dict | None:
    """Resolve a typed molecule name only when it IS that molecule (salt/synonym aware)."""
    key = moiety_key(query)
    if not key:
        return None
    typed = " ".join(query.lower().split())
    cur.execute("SELECT ingredient_id, generic_name::text, atc_code IS NOT NULL FROM ingredients")
    hits = [(iid, name, atc) for iid, name, atc in cur.fetchall() if moiety_key(name) == key]
    if not hits:
        return None
    hits.sort(key=lambda h: (h[1].lower() != typed, h[1].lower() != key, not h[2], len(h[1]), h[0]))
    return resolve_direct_ingredient(cur, hits[0][1], ingredient_id=hits[0][0])


def resolve_typed_medicine(cur: psycopg.Cursor, raw_name: str) -> tuple[dict | None, dict]:
    """Resolve free text to one product or molecule, or refuse and offer suggestions.

    Only a name that is really the same name is accepted: the exact brand, the exact
    molecule, or a brand that begins with the typed words. A look-alike is never
    accepted on similarity alone: "sodium valproate" once resolved to Sodium nitrite
    injection this way, and the prescription was then reported as LOW risk.
    """
    info: dict = {"match_type": None, "suggestions": [], "note": None}
    typed = _norm_name(raw_name)
    name_only = _strip_dose(raw_name)
    has_dose = name_only != " ".join(raw_name.lower().split())
    generic = resolve_generic_exact(cur, raw_name) or (resolve_generic_exact(cur, name_only) if has_dose else None)
    if generic and not has_dose:
        info["match_type"] = "generic"
        return generic, info

    candidates = find_brand_candidates(cur, raw_name, limit=25)
    exact = [c for c in candidates if _norm_name(c["brand_name"]) == typed]
    prefix = [c for c in candidates if _norm_name(c["brand_name"]).startswith(typed + " ")]
    accepted = exact or prefix

    details = []
    for cand in accepted[:12]:
        detail = get_product_detail(cur, cand["product_id"], cand["match_score"])
        if detail and detail["composition"]:
            details.append(detail)

    def molecules(d: dict) -> frozenset[str]:
        return frozenset(moiety_key(c["generic_name"]) for c in d["composition"])

    if generic:
        # "clarithromycin 500" means that molecule, never a combination kit containing it.
        wanted = molecules(generic)
        details = [d for d in details if molecules(d) == wanted]
        if not details:
            info["match_type"] = "generic"
            return generic, info

    if details:
        chosen = details[0]
        info["match_type"] = "exact_brand" if exact else "brand_prefix"
        others = [d for d in details[1:] if molecules(d) != molecules(chosen)]
        if others:
            info["note"] = (
                f"Several products match '{raw_name}' with DIFFERENT ingredients. Assumed "
                f"{chosen['brand_name']} ({' + '.join(c['generic_name'] for c in chosen['composition'])}); "
                f"another is {others[0]['brand_name']} "
                f"({' + '.join(c['generic_name'] for c in others[0]['composition'])})."
            )
        return chosen, info

    fuzzy = resolve_direct_ingredient(cur, name_only)
    if fuzzy:
        info["suggestions"].append(fuzzy["composition"][0]["generic_name"])
    for cand in candidates:
        if len(info["suggestions"]) >= 4:
            break
        if cand["brand_name"] not in info["suggestions"]:
            info["suggestions"].append(cand["brand_name"])
    return None, info


def find_coverage_gaps(
    cur: psycopg.Cursor,
    unique_ingredients: dict[str, dict],
    ruled_pairs: set[tuple[str, str]],
    pctx: "PatientContext | None",
) -> dict:
    """Say what ARPA holds NO rule for.

    The registries list known problems only; there is no record anywhere that says
    "checked, safe together". So silence about a pair means "not known to ARPA",
    and that has to be stated pair by pair, not per drug: simvastatin and
    gemfibrozil each have rules, but not with each other.
    """
    ids = sorted(unique_ingredients, key=lambda i: unique_ingredients[i]["generic_name"].lower())
    name = {i: unique_ingredients[i]["generic_name"] for i in ids}
    pairs = [(a, b) for n, a in enumerate(ids) for b in ids[n + 1:]]
    unruled = [(a, b) for a, b in pairs if ((a, b) if a < b else (b, a)) not in ruled_pairs]

    def without_record(table: str) -> list[str]:
        if not ids or not table_exists(cur, table):
            return [name[i] for i in ids]
        rows = fetch_registry_rows(
            cur,
            f"SELECT DISTINCT ingredient_id FROM {_safe_table(table)} WHERE ingredient_id = ANY(%s)",
            ids
        )
        have = {r[0] for r in rows}
        return [name[i] for i in ids if i not in have]

    pregnancy = ((pctx.pregnancy_status if pctx else None) or "").strip().lower()
    return {
        "pairs_total": len(pairs),
        "pairs_with_rule": len(pairs) - len(unruled),
        "pairs_without_rule": [{"drug_a": name[a], "drug_b": name[b]} for a, b in unruled],
        "no_pregnancy_record": without_record("ingredient_pregnancy_risks") if pregnancy in ("pregnant", "unknown") else [],
        "no_renal_record": without_record("ingredient_renal_thresholds") if pctx and pctx.egfr is not None else [],
        "no_qt_serotonin_record": without_record("ingredient_qt_serotonin_registry"),
    }


def query_by_composition(cur: psycopg.Cursor, query: str, limit: int = 40) -> list[dict]:
    base_select = """
        SELECT
            p.product_id, p.brand_name::text, COALESCE(p.manufacturer, 'Unknown'),
            COALESCE(p.dosage_form, p.product_type, 'Unknown'), i.generic_name::text,
            pi.strength_value, pi.strength_unit, pi.basis,
            (SELECT COUNT(*) FROM product_ingredients pi2 WHERE pi2.product_id = p.product_id AND pi2.is_active = TRUE) AS ing_count,
            (
                SELECT STRING_AGG(
                    i2.generic_name::text || ' ' ||
                    TRIM(TRAILING '.' FROM TRIM(TRAILING '0' FROM pi2.strength_value::text)) ||
                    ' ' || pi2.strength_unit,
                    ' + ' ORDER BY pi2.strength_value DESC, i2.generic_name
                )
                FROM product_ingredients pi2
                JOIN ingredients i2 ON i2.ingredient_id = pi2.ingredient_id
                WHERE pi2.product_id = p.product_id AND pi2.is_active = TRUE
            ) AS full_composition
        FROM ingredients i
        JOIN product_ingredients pi ON pi.ingredient_id = i.ingredient_id
        JOIN drug_products p ON p.product_id = pi.product_id
        WHERE pi.is_active = TRUE
    """
    cur.execute(
        base_select
        + """
          AND (
              LOWER(i.generic_name::text) = LOWER(%(q)s)
              OR UPPER(COALESCE(i.atc_code, '')) = UPPER(%(q)s)
              OR EXISTS (
                  SELECT 1 FROM drug_identifiers di
                  WHERE di.entity_type = 'ingredient'
                    AND di.entity_id = i.ingredient_id
                    AND di.identifier_type = 'ATC'
                    AND UPPER(di.identifier_value::text) = UPPER(%(q)s)
              )
          )
        ORDER BY ing_count ASC, p.brand_name
        LIMIT %(limit)s;
        """,
        {"q": query, "limit": limit},
    )
    rows = cur.fetchall()
    if not rows:
        cur.execute(
            base_select
            + """
              AND (
                  LOWER(i.generic_name::text) LIKE LOWER(%(like)s)
                  OR similarity(LOWER(i.generic_name::text), LOWER(%(q)s)) >= 0.55
              )
            ORDER BY
                similarity(LOWER(i.generic_name::text), LOWER(%(q)s)) DESC,
                ing_count ASC,
                p.brand_name
            LIMIT %(limit)s;
            """,
            {"q": query, "like": f"%{query}%", "limit": limit},
        )
        rows = cur.fetchall()

    return [
        {
            "product_id": pid,
            "brand_name": bname,
            "manufacturer": mfr,
            "dosage_form": dform,
            "matched_ingredient": generic,
            "strength_display": f"{fmt_num(val)} {unit} {basis}".strip(),
            "ingredient_count": int(ing_cnt),
            "is_combination": int(ing_cnt) > 1,
            "full_composition": full_comp,
        }
        for pid, bname, mfr, dform, generic, val, unit, basis, ing_cnt, full_comp in rows
    ]


def _matches_atc_prefixes(atc_code: str | None, prefixes: list[str], is_systemic: bool) -> bool:
    if not atc_code:
        return False
    atc_u = atc_code.upper()
    for p in prefixes:
        pu = p.upper()
        if not is_systemic and pu in ("M01A", "H02AB"):
            continue
        if atc_u.startswith(pu):
            return True
    return False


def evaluate_nice_rules(cur: psycopg.Cursor, unique_ingredients: dict[str, dict]) -> list[dict]:
    if not unique_ingredients or not table_exists(cur, "nice_review_rules"):
        return []

    cur.execute(
        """
        SELECT
            rule_code, rule_name, category, severity, trigger_type,
            trigger_config, clinical_rationale, recommended_action, ref_code
        FROM nice_review_rules
        ORDER BY rule_code
        """
    )
    rules = cur.fetchall()
    triggered: list[dict] = []
    poly10_fired = False

    for r in rules:
        if r[0] == "NICE_POLY_10":
            cfg = json.loads(r[5]) if isinstance(r[5], str) else (r[5] or {})
            if len(unique_ingredients) >= int(cfg.get("min_active_ingredients", 10)):
                poly10_fired = True

    for rule_code, rule_name, category, severity, trigger_type, raw_cfg, rationale, action, ref_code in rules:
        cfg = json.loads(raw_cfg) if isinstance(raw_cfg, str) else (raw_cfg or {})
        matched_items: list[str] = []
        details = ""
        mitigated = False
        mitigation_note = None
        effective_severity = severity

        if trigger_type == "DRUG_COUNT":
            if rule_code == "NICE_POLY_05" and poly10_fired:
                continue
            threshold = int(cfg.get("min_active_ingredients", 5))
            if len(unique_ingredients) >= threshold:
                matched_items = [u["generic_name"] for u in unique_ingredients.values()]
                details = (
                    f"{len(unique_ingredients)} unique active ingredients detected across "
                    f"prescribed medicines (threshold: {threshold}+)."
                )

        elif trigger_type == "DUPLICATE_SALT":
            min_occ = int(cfg.get("min_occurrences", 2))
            dups = [u for u in unique_ingredients.values() if u["occurrences"] >= min_occ]
            if dups:
                dup_parts = []
                for u in dups:
                    matched_items.append(u["generic_name"])
                    totals = ", ".join(f"{fmt_num(v)} {unit}" for unit, v in u["strength_totals"].items())
                    brand_list = ", ".join(u["brands"])
                    dup_parts.append(
                        f"{u['generic_name']} appears {u['occurrences']}x ({brand_list})"
                        + (f" — combined unit load: {totals}" if totals else "")
                    )
                details = "; ".join(dup_parts)

        elif trigger_type == "DUPLICATE_ATC4":
            min_dist = int(cfg.get("min_distinct_ingredients", 2))
            excludes = [p.upper() for p in cfg.get("exclude_prefixes", [])]
            atc4_groups: dict[str, list[dict]] = {}
            for u in unique_ingredients.values():
                atc = u.get("primary_atc")
                if not atc or len(atc) < 5:
                    continue
                if any(atc.upper().startswith(ex) for ex in excludes):
                    continue
                atc4_groups.setdefault(atc[:5].upper(), []).append(u)

            overlaps = []
            for atc4, members in atc4_groups.items():
                if len(members) >= min_dist:
                    cur.execute("SELECT atc_name::text FROM who_atc_codes WHERE atc_code = %s", (atc4,))
                    cname_row = cur.fetchone()
                    cname = cname_row[0] if cname_row else atc4
                    names = [m["generic_name"] for m in members]
                    matched_items.extend(names)
                    overlaps.append(f"{atc4} ({cname}): {' + '.join(names)}")
            if overlaps:
                details = "; ".join(overlaps)

        elif trigger_type == "ATC_COMBO":
            all_groups = cfg.get("all_groups", [])
            group_matches: list[list[dict]] = []
            all_matched_ids: set[str] = set()
            for grp in all_groups:
                hits = [
                    u for u in unique_ingredients.values()
                    if _matches_atc_prefixes(u.get("primary_atc"), grp, u["is_systemic"])
                ]
                group_matches.append(hits)
                for h in hits:
                    all_matched_ids.add(h["ingredient_id"])

            if group_matches and all(len(g) > 0 for g in group_matches) and len(all_matched_ids) >= len(all_groups):
                matched_items = sorted({h["generic_name"] for g in group_matches for h in g})
                group_desc = [
                    " / ".join(sorted({f"{h['generic_name']} ({h['primary_atc']})" for h in g}))
                    for g in group_matches
                ]
                details = "Combined regimen: " + " + ".join(group_desc)

                mit_prefixes = cfg.get("mitigated_by_prefixes", [])
                if mit_prefixes:
                    mit_hits = [
                        u["generic_name"]
                        for u in unique_ingredients.values()
                        if _matches_atc_prefixes(u.get("primary_atc"), mit_prefixes, u["is_systemic"])
                    ]
                    if mit_hits:
                        mitigated = True
                        mitigation_note = (
                            f"Partial mitigation detected on prescription: {', '.join(sorted(set(mit_hits)))} "
                            "(PPI gastroprotection)."
                        )
                        if effective_severity == "High":
                            effective_severity = "Moderate"

        elif trigger_type == "ATC_MULTI_COUNT":
            prefixes = cfg.get("prefixes", [])
            min_dist = int(cfg.get("min_distinct_ingredients", 2))
            hits = [
                u for u in unique_ingredients.values()
                if _matches_atc_prefixes(u.get("primary_atc"), prefixes, u["is_systemic"])
            ]
            if len(hits) >= min_dist:
                matched_items = [h["generic_name"] for h in hits]
                hit_labels = [f"{h['generic_name']} ({h['primary_atc']})" for h in hits]
                details = f"{len(hits)} cumulative agents detected: {', '.join(hit_labels)}."

        elif trigger_type == "ATC_PREFIX":
            prefixes = cfg.get("prefixes", [])
            hits = [
                u for u in unique_ingredients.values()
                if _matches_atc_prefixes(u.get("primary_atc"), prefixes, u["is_systemic"])
            ]
            if hits:
                matched_items = [h["generic_name"] for h in hits]
                hit_labels = [f"{h['generic_name']} ({h['primary_atc']})" for h in hits]
                details = "Present in regimen: " + ", ".join(hit_labels)

        if matched_items:
            triggered.append(
                {
                    "rule_code": rule_code,
                    "rule_name": rule_name,
                    "category": category,
                    "severity": effective_severity,
                    "base_severity": severity,
                    "mitigated": mitigated,
                    "mitigation_note": mitigation_note,
                    "matched_ingredients": sorted(set(matched_items)),
                    "details": details,
                    "clinical_rationale": rationale,
                    "recommended_action": action,
                    "ref_code": ref_code,
                }
            )

    triggered.sort(key=lambda x: (NICE_SEV_ORDER.get(x["severity"], 9), x["category"], x["rule_code"]))
    return triggered


def scan_nrces_interaction_mentions(
    unique_ingredients: dict[str, dict],
    structured_ddi_pairs: set[tuple[str, str]],
) -> list[dict]:
    """Detects when one drug's NRCeS interaction text mentions another prescribed salt."""
    mentions: list[dict] = []
    seen_pairs: set[tuple[str, str]] = set()
    items = list(unique_ingredients.values())

    for src in items:
        text = src.get("nrces_interactions_text") or ""
        if not text:
            continue
        for other in items:
            if src["ingredient_id"] == other["ingredient_id"]:
                continue
            other_name = other["generic_name"].strip()
            if len(other_name) < 4:
                continue
            pair = (
                (src["ingredient_id"], other["ingredient_id"])
                if src["ingredient_id"] < other["ingredient_id"]
                else (other["ingredient_id"], src["ingredient_id"])
            )
            if pair in structured_ddi_pairs or pair in seen_pairs:
                continue
            if re.search(rf"\b{re.escape(other_name)}\b", text, flags=re.IGNORECASE):
                seen_pairs.add(pair)
                mentions.append(
                    {
                        "source_ingredient": src["generic_name"],
                        "mentioned_ingredient": other_name,
                        "source_brands": src["brands"],
                        "mentioned_brands": other["brands"],
                        "excerpt": text[:450] + ("..." if len(text) > 450 else ""),
                        "source": "NRCeS_CDCI",
                    }
                )
    return mentions


class PatientContext(BaseModel):
    # Free text as the prescriber wrote it ("sulfa drugs", "penicillin").
    # Matched against allergy_classes.patient_terms; anything ARPA cannot map
    # is reported back as unmatched rather than quietly ignored, because an
    # allergy the system did not understand is the one that hurts someone.
    allergies: list[str] | None = None
    age: int | None = None
    egfr: float | None = None
    hepatic_status: str | None = None        # normal, abnormal, not_entered, unknown
    pregnancy_status: str | None = None      # Pregnant, Not pregnant, Not applicable, Unknown
    has_asthma_copd: bool | None = None
    potassium_meq_l: float | None = None


class SyncRequest(BaseModel):
    query: str
    limit: int = 25


class ConfirmedItem(BaseModel):
    name: str
    kind: Literal["brand", "generic"]
    product_id: str | None = None


class PrescriptionAuditRequest(BaseModel):
    medicines: list[str] = Field(..., min_length=1, description="List of Indian brand names or generic molecule names")
    confirmed_items: list[ConfirmedItem] | None = Field(
        None,
        description="Items the doctor confirmed on the Scribe pad; matched by name, resolved by exact product_id",
    )
    live_sync: bool = Field(
        default_factory=lambda: config.LIVE_SYNC_DEFAULT,
        description=(
            "Fetch unknown brands from Eka Care during the audit. Off by default: "
            "it makes latency unbounded and the same prescription non-reproducible, "
            "because the database changes mid-request."
        ),
    )
    include_theoretical: bool = Field(
        False,
        description="Include Scheife 'Theoretical' mechanistic extrapolation DDIs",
    )
    patient_context: PatientContext | None = Field(
        None,
        description="Optional patient clinical context (age, eGFR, hepatic_status, pregnancy_status, has_asthma_copd, potassium_meq_l)",
    )


# Organ systems a patient's own condition makes immediately relevant.
PATIENT_ORGAN_TRIGGERS = {
    "NEPHROTOXICITY": "reduced kidney function (eGFR)",
    "HEPATOTOXICITY": "abnormal liver function",
    "REPRODUCTIVE": "pregnancy",
    "PULMONARY": "asthma / COPD",
    "CARDIOTOXICITY": "low potassium",
}


def split_organ_findings(
    organ_map: dict[str, list[dict]], pctx: "PatientContext"
) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    """Separate organ findings that need action on THIS prescription from the rest.

    Almost every systemic drug carries a moderate organ-toxicity entry, so showing
    them all flags seven organ systems on a routine prescription and teaches the
    prescriber to ignore the panel. Nothing is dropped: the remainder is returned
    as a reference profile the UI keeps one tap away.

    A finding is actionable when any of these holds:
      - the drug's risk tier for that organ is HIGH_ESTABLISHED;
      - the patient's own context makes that organ system relevant (low eGFR,
        abnormal liver, pregnancy, asthma/COPD, low potassium);
      - two or more drugs with a HIGH_ESTABLISHED tier stack on the same organ.

    Several drugs each carrying a moderate entry is NOT by itself a reason: on a
    routine prescription that is true of nearly every organ system, which is the
    noise this split exists to remove. Where a finding is actionable for one of
    the reasons above, the number of drugs affecting that organ is added as
    context.
    """
    patient_organs: dict[str, str] = {}
    if pctx.egfr is not None and pctx.egfr < 60:
        patient_organs["NEPHROTOXICITY"] = f"patient eGFR {fmt_num(pctx.egfr)}"
    if (pctx.hepatic_status or "").lower() == "abnormal":
        patient_organs["HEPATOTOXICITY"] = "abnormal liver function"
    if (pctx.pregnancy_status or "").lower() == "pregnant":
        patient_organs["REPRODUCTIVE"] = "patient is pregnant"
    if pctx.has_asthma_copd:
        patient_organs["PULMONARY"] = "asthma / COPD"
    if pctx.potassium_meq_l is not None and pctx.potassium_meq_l < 3.5:
        patient_organs["CARDIOTOXICITY"] = f"potassium {fmt_num(pctx.potassium_meq_l)} mEq/L"

    actionable: dict[str, list[dict]] = {}
    reference: dict[str, list[dict]] = {}
    for organ, rows in organ_map.items():
        if not rows:
            continue
        n_drugs = len({r["ingredient_id"] for r in rows})
        n_high = len({r["ingredient_id"] for r in rows if r["risk_tier"] == "HIGH_ESTABLISHED"})
        stacked_high = n_high >= 2
        for r in rows:
            reasons: list[str] = []
            if r["risk_tier"] == "HIGH_ESTABLISHED":
                reasons.append("high established risk")
            if organ in patient_organs:
                reasons.append(patient_organs[organ])
            if stacked_high:
                reasons.append(f"{n_high} high-risk drugs affect this organ")
            if reasons:
                if n_drugs >= 2 and not stacked_high:
                    reasons.append(f"{n_drugs} drugs in this prescription affect this organ")
                actionable.setdefault(organ, []).append({**r, "why_flagged": reasons})
            else:
                reference.setdefault(organ, []).append(r)
    return actionable, reference


def evaluate_allergies(
    cur: psycopg.Cursor,
    unique_ingredients: dict[str, dict],
    patient_context: "PatientContext | None",
) -> dict:
    """Match what the patient is allergic to against what is being prescribed.

    Two kinds of finding, kept apart deliberately:
      - direct: the drug IS in the class the patient reacted to. Contraindicated.
      - cross-class: a different class with possible cross-reactivity. Reported
        lower, and labelled as such, because it is a clinical judgement the
        prescriber has to make with the actual reaction history in front of them.

    Anything the patient typed that ARPA could not map to a class is returned in
    `unmatched_terms`. Silence there would be the worst possible outcome: the
    prescriber sees an allergy on the screen and assumes it was checked.
    """
    pctx = patient_context or PatientContext()
    terms = [t.strip().lower() for t in (pctx.allergies or []) if t and t.strip()]
    result = {"alerts": [], "unmatched_terms": [], "classes_checked": [],
              "table_missing": False}
    if not terms:
        return result
    if not table_exists(cur, "allergy_classes"):
        result["table_missing"] = True
        result["unmatched_terms"] = terms
        return result

    cur.execute(
        "SELECT allergy_key, label, atc_prefixes, name_patterns, patient_terms,"
        " clinical_note, reviewed_by FROM allergy_classes"
    )
    classes = [
        {"key": r[0], "label": r[1], "prefixes": r[2] or [], "names": r[3] or [],
         "terms": r[4] or [], "note": r[5], "reviewed_by": r[6]}
        for r in cur.fetchall()
    ]

    matched: dict[str, dict] = {}
    unmatched: list[str] = []
    for term in terms:
        hit = None
        for c in classes:
            if any(term == t or term in t or t in term for t in c["terms"]) or term == c["key"]:
                hit = c
                break
        if hit:
            matched[hit["key"]] = hit
            result["classes_checked"].append({"term": term, "class": hit["label"]})
        else:
            unmatched.append(term)

    # Food and excipient allergens are checked for EVERY term, including ones no
    # drug-allergy class knows. "sesame" and "isabgol" are not drug classes, and
    # before this ran they fell straight into unmatched_terms while a
    # contraindicated excipient sat in the prescription.
    excipient_alerts, reassurances, excipient_terms = _excipient_allergen_alerts(
        cur, unique_ingredients, terms
    )
    result["reassurances"] = reassurances
    for term in excipient_terms:
        if not any(c["term"] == term for c in result["classes_checked"]):
            result["classes_checked"].append({"term": term, "class": "food or excipient allergen"})
    result["unmatched_terms"] = [t for t in unmatched if t not in excipient_terms]

    if not matched:
        result["alerts"] = sorted(
            excipient_alerts,
            key=lambda a: (SEVERITY_ORDER.get(a["severity"], 9), a["generic_name"]),
        )
        return result

    cross: dict[str, list[dict]] = {}
    if table_exists(cur, "allergy_cross_reactions"):
        cur.execute(
            "SELECT allergy_key, cross_class_key, severity, clinical_note, reviewed_by"
            "  FROM allergy_cross_reactions WHERE allergy_key = ANY(%s)",
            (list(matched.keys()),),
        )
        for key, other, sev, note, rev in cur.fetchall():
            cross.setdefault(other, []).append(
                {"from": key, "severity": sev, "note": note, "reviewed_by": rev}
            )

    by_key = {c["key"]: c for c in classes}

    def class_of(ing: dict) -> list[str]:
        atc = (ing.get("primary_atc") or "")
        name = (ing.get("generic_name") or "").lower()
        keys = []
        for c in classes:
            if atc and any(atc.startswith(p) for p in c["prefixes"]):
                keys.append(c["key"]); continue
            if any(pat in name for pat in c["names"]):
                keys.append(c["key"])
        return keys

    for iid, ing in unique_ingredients.items():
        for key in class_of(ing):
            if key in matched:
                c = matched[key]
                result["alerts"].append({
                    "kind": "direct",
                    "severity": "Contraindicated",
                    "generic_name": ing["generic_name"],
                    "brands": sorted(set(ing.get("brands") or [])),
                    "allergy_class": c["label"],
                    "clinical_management":
                        f"The patient reports an allergy to {c['label'].lower()} and "
                        f"{ing['generic_name']} belongs to that class. Do not prescribe "
                        f"unless the reported reaction has been reviewed and excluded.",
                    "evidence_note": c["note"],
                    "reviewed_by": c["reviewed_by"],
                })
            elif key in cross:
                for x in cross[key]:
                    src_label = by_key.get(x["from"], {}).get("label", x["from"])
                    result["alerts"].append({
                        "kind": "cross_class",
                        "severity": x["severity"],
                        "generic_name": ing["generic_name"],
                        "brands": sorted(set(ing.get("brands") or [])),
                        "allergy_class": by_key.get(key, {}).get("label", key),
                        "clinical_management":
                            f"The patient reports an allergy to {src_label.lower()}. "
                            f"{ing['generic_name']} is a different class, but cross-reactivity "
                            f"is possible. {x['note']}",
                        "evidence_note": x["note"],
                        "reviewed_by": x["reviewed_by"],
                    })

    result["alerts"].extend(excipient_alerts)

    result["alerts"].sort(key=lambda a: (SEVERITY_ORDER.get(a["severity"], 9), a["generic_name"]))
    return result


# What an excipient row means for the prescriber. A row marked 'not_a_reason'
# is deliberately absent: it is a reassurance, never an alert.
_EXCIPIENT_SEVERITY = {
    "contraindicated": "Contraindicated",
    "monitor": "Major",
    "trace_possible": "Moderate",
    "ask": "Moderate",
    "high_sensitivity_only": "Minor",
}


def _excipient_allergen_alerts(
    cur: psycopg.Cursor, unique_ingredients: dict[str, dict], terms: list[str]
) -> tuple[list[dict], list[dict], set[str]]:
    """Food and excipient allergens, matched on the drug's ATC code.

    The allergen is usually in the excipient, not the active ingredient, so it
    changes with the brand: an alert here always says to check the pack in hand.

    One row type says the opposite -- that a named allergen is NOT a reason to
    avoid the drug (shellfish allergy is not iodine allergy). Those are returned
    separately as reassurances, because turning one into an alert would invent a
    contraindication out of a sentence written to prevent one.
    """
    if not terms or not table_exists(cur, "atc_excipient_allergens"):
        return [], [], set()

    codes = {
        (u.get("primary_atc") or ""): iid
        for iid, u in unique_ingredients.items()
        if u.get("primary_atc")
    }
    if not codes:
        return [], [], set()

    cur.execute(
        """
        SELECT atc_code, allergen, patient_terms, confidence, action, note,
               source_document, reviewed_by
        FROM atc_excipient_allergens
        WHERE atc_code = ANY(%s)
        """,
        (list(codes.keys()),),
    )
    # Two of the source PDFs cover overlapping ATC ranges, so the same drug and
    # allergen can arrive twice. The doctor is shown it once, at the strongest
    # action either source gives, with both sources named.
    strongest: dict[tuple[str, str], dict] = {}
    reassurances: list[dict] = []
    terms_understood: set[str] = set()
    for code, allergen, pterms, confidence, action, note, doc, reviewed_by in cur.fetchall():
        term_hit = next(
            (t for t in terms if any(t == p or t in p or p in t for p in (pterms or []))),
            None,
        )
        if not term_hit:
            continue
        terms_understood.add(term_hit)
        ing = unique_ingredients[codes[code]]
        common = {
            "generic_name": ing["generic_name"],
            "brands": sorted(set(ing.get("brands") or [])),
            "allergy_class": allergen,
            "atc_code": code,
            "patient_term": term_hit,
            "confidence": confidence,
            "evidence_note": note,
            "source_document": doc,
            "reviewed_by": reviewed_by,
        }
        if action == "not_a_reason":
            reassurances.append({
                **common,
                "kind": "excipient_not_a_reason",
                "clinical_management":
                    f"The patient reports an allergy to {allergen.lower()}, but this is "
                    f"not a reason to avoid {ing['generic_name']}. {note}",
            })
            continue
        alert = {
            **common,
            "kind": "excipient",
            "severity": _EXCIPIENT_SEVERITY.get(action, "Moderate"),
            "action": action,
            "clinical_management":
                f"The patient reports an allergy to {allergen.lower()}. {note} "
                + ("Confirmed in a source for at least one product under this code. "
                   if confidence == "confirmed"
                   else "Not confirmed for a specific product: from general knowledge. ")
                + "The allergen is usually an excipient, so it changes with the brand: "
                  "check the pack in hand.",
        }
        key = (ing["ingredient_id"], allergen)
        held = strongest.get(key)
        if held is None or SEVERITY_ORDER.get(alert["severity"], 9) < SEVERITY_ORDER.get(
            held["severity"], 9
        ):
            if held is not None:
                alert["source_document"] = f"{alert['source_document']}; {held['source_document']}"
            strongest[key] = alert
        elif doc not in held["source_document"]:
            held["source_document"] += f"; {doc}"
    return list(strongest.values()), reassurances, terms_understood


# ---------------------------------------------------------------------------
# Adverse reactions, as a ranked list instead of a paragraph
# ---------------------------------------------------------------------------
# How often, in the words the labels themselves use.
_ADR_FREQ_WORDS = [
    (re.compile(r"\bvery common\b", re.I), "very common"),
    (re.compile(r"\b(uncommon|infrequent|less common)\b", re.I), "uncommon"),
    (re.compile(r"\b(rare|isolated cases|single cases|very rare)\b", re.I), "rare"),
    (re.compile(r"\bcommon\b", re.I), "common"),
]
# A reaction that can kill or disable, whatever its frequency. A rare one still
# leads the list, with "rare" printed on it: hiding it under a frequency is how
# a prescriber misses the one that matters.
_ADR_SERIOUS = re.compile(
    r"anaphyla|angioedema|agranulocytos|aplas|pancytopen|neutropen|thrombocytopen|"
    r"myelosuppress|low blood counts|hepatit|hepatic failure|liver failure|cholestas|"
    r"rhabdomyolys|stevens|toxic epidermal|\bTEN\b|\bDRESS\b|\bQT\b|torsade|arrhythm|"
    r"bradycard|conduction delay|seizure|convuls|\bcoma\b|respiratory depression|"
    r"haemorrhag|hemorrhag|\bbleed|nephrit|renal failure|kidney injury|suicid|fatal|"
    r"\bdeath\b|birth defect|abortion|premature birth|uterine rupture|perforat|"
    r"\bshock\b|infarct|stroke|psychos|lactic acidosis|hyperkal|hypocalc|"
    r"dystonia|extrapyramidal|parkinsonism|tardive|dyskinesia|neuroleptic malignant|"
    r"serotonin syndrome|severe skin|blistering|erythema multiforme|lupus|pancreatit|"
    r"\bileus\b|bowel obstruction|ketoacidosis|encephalopath|hypoglyca?em|visual loss|"
    r"hearing loss|tendon rupture|osteonecrosis|interstitial lung|pulmonary fibrosis|"
    r"hyperthermia|\bsepsis\b|adrenal (crisis|insufficiency)", re.I)
_ADR_RANK = {"serious": 0, "very common": 1, "common": 2, "not stated": 3,
             "uncommon": 4, "rare": 5}
_LEADING_QUALIFIER = re.compile(
    r"^\s*(very common|common|uncommon|infrequent|less common|very rare|rare|serious)\s*[:\-]\s*",
    re.I)
# A fragment opening with one of these is not a reaction of its own: it says
# when or in whom the one before it happens. "Confusion or agitation, mainly in
# older adults" is one reaction, not a reaction plus "mainly in older adults".
_ADR_CONTINUATION = re.compile(
    r"^(mainly|chiefly|especially|particularly|usually|typically|often|more often|"
    r"mostly|notably|including|in patients|in the elderly|in older|at doses|at high|"
    r"then |with |after |during |on long|when )", re.I)
# A bracket holding nothing but a frequency word is shown as a badge instead.
_BARE_FREQUENCY_BRACKET = re.compile(
    r"\s*\((very common|common|uncommon|infrequent|less common|very rare|rare)\)\s*$", re.I)


def _split_adr_items(sentence: str) -> list[str]:
    """Split one sentence into items without cutting inside a bracket.

    "Headache (3.5% at 1,600 mg/day vs 2.3% placebo), diarrhoea" must not split
    on the comma inside the figures.
    """
    items, buf, depth = [], [], 0
    for ch in sentence:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        if ch in ",;" and depth == 0:
            items.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    items.append("".join(buf))
    out = []
    for item in items:
        # "nystagmus, dystonic reactions, and hallucinations" -> drop the "and"
        # that the Oxford comma left at the front. Never split on "and" itself:
        # "Diarrhoea and abdominal pain" is one reaction phrase, not two.
        item = re.sub(r"^\s*(and|or)\s+", "", item.strip(), flags=re.I).strip(" .")
        if len(item) > 2:
            out.append(item)
    return out


def _adr_frequency(item: str, inherited: str | None) -> str:
    """How often this reaction is, from the item, else from its sentence."""
    bracket = re.search(r"\(([^)]*)\)", item)
    hay = bracket.group(1) if bracket else ""
    for pattern, word in _ADR_FREQ_WORDS:
        if pattern.search(hay):
            return word
    percent = re.search(r"(\d+(?:\.\d+)?)\s*%", hay)
    if percent:
        value = float(percent.group(1))
        return "very common" if value >= 10 else "common" if value >= 1 else "uncommon"
    if inherited:
        return inherited
    for pattern, word in _ADR_FREQ_WORDS:
        if pattern.search(item):
            return word
    return "not stated"


# The characters a UTF-8 string turns into when it is read as cp1252. Counting
# them says whether a repair pass actually helped.
# Words that mark a colon as introducing a list, not labelling a value.
_LIST_LEAD_IN = re.compile(
    r"\b(contraindicat\w*|indicat\w*|includ\w*|following|reactions?|effects?|"
    r"toxicit\w*|precautions?|warnings?|symptoms?|comprise[sd]?|are|is)\b", re.I)

# An item that is only a connective, or a lead-in whose list never arrived.
_NOT_AN_ITEM = re.compile(r"^(also|and|or|but|however|moreover|further(more)?)$", re.I)

_MOJIBAKE_CHARS = set("ÃÂâ€‚ƒ„…†‡ˆ‰Š‹ŒŽ‘’“”•–—˜™šœžŸ¡¢£¤¥¦§¨©«¬®¯°±²³´µ¶·¸¹º»¼½¾¿")


def _mojibake_score(text: str) -> int:
    return sum(1 for ch in text if ch in _MOJIBAKE_CHARS)


def _best_repair(text: str) -> str:
    """Decode until the damage stops shrinking.

    Done per sentence: one sentence here needs a single pass and another needs
    three, and a shared loop stops at the first that cannot be decoded, leaving
    the rest mangled.
    """
    best, current = text, text
    for _ in range(4):
        for codec in ("cp1252", "latin-1"):
            try:
                decoded = current.encode(codec).decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
            break
        else:
            break
        current = decoded
        if _mojibake_score(current) < _mojibake_score(best):
            best = current
    return best


def repair_label_text(text: str | None) -> str | None:
    """Undo double-encoded UTF-8, and drop a sentence the source repeats.

    Some NRCeS rows were stored after UTF-8 bytes were read as cp1252, so an
    em dash arrives as "a-EUR-" and worse. Warfarin's contraindications then
    appear three times over, because the repeats differ only by that damage.
    The text is a clinician's to read: it has to be legible and said once.
    """
    if not text:
        return text
    text = " ".join(_best_repair(part) for part in re.split(r"(?<=[.])\s+", text))

    seen: set[str] = set()
    kept: list[str] = []
    for sentence in re.split(r"(?<=[.])\s+", text):
        stripped = sentence.strip()
        if not stripped:
            continue
        key = re.sub(r"[^a-z0-9]+", "", stripped.lower())
        if key in seen:
            continue
        seen.add(key)
        kept.append(stripped)
    return " ".join(kept)


def split_clinical_list(text: str | None, limit: int = 24) -> list[str]:
    """Turn a prose list ("contraindications include: a, b, c") into items.

    Same splitting rules as the reaction lists: brackets hold, "and" never
    splits a phrase, and a trailing qualifier clause stays with its item.
    """
    text = repair_label_text(text)
    if not text:
        return []
    items: list[str] = []
    for sentence in re.split(r"(?<=[.])\s+(?=[A-Z0-9])", text):
        sentence = sentence.strip()
        if not sentence:
            continue
        # "Absolute contraindications to warfarin include: a, b, c" -- the list
        # is what follows the colon; the lead-in is not an item.
        # A colon only introduces a list when the words before it say so.
        # "Oral LD50 (rat): 1 g/kg" is a label and its value, and stripping
        # the label leaves a dose with nothing to say what it measures.
        lead, _, tail = sentence.partition(":")
        body = sentence
        if (tail and len(lead) < 90 and _LIST_LEAD_IN.search(lead)
                and ("," in tail or ";" in tail)):
            body = tail
        # The same lead-in also appears without a colon ("Absolute
        # contraindications include Large esophageal varices, ...").
        body = re.sub(r"^\s*[A-Z][^,.:]{0,80}?\binclude[sd]?\b\s*", "", body)
        for item in _split_adr_items(body):
            if _NOT_AN_ITEM.match(item.strip(" .")) or item.rstrip().endswith(":"):
                continue
            if _ADR_CONTINUATION.match(item) and items:
                items[-1] += f", {item}"
                continue
            items.append(item[0].upper() + item[1:])

    # The same item often arrives twice, once from each repeat of a sentence the
    # source duplicated with different encoding damage.
    seen: set[str] = set()
    unique: list[str] = []
    for item in items:
        key = re.sub(r"[^a-z0-9]+", "", item.lower())
        if not key or key in seen:
            continue
        # A repeated sentence can also arrive as two earlier items run together.
        # If taking out what has already been listed leaves almost nothing, this
        # item says nothing new.
        remainder = key
        for other in seen:
            remainder = remainder.replace(other, "")
        if len(remainder) < len(key) * 0.2:
            continue
        seen.add(key)
        unique.append(item)
    return unique[:limit]


def extract_adverse_effects(adr_text: str, drug: str, source: str) -> list[dict]:
    """Turn a label's ADR paragraph into separate reactions, ranked.

    This only reformats: every item keeps the sentence it came from in
    `verbatim`, so the prescriber can read the original wording. A sentence
    that opens with a qualifier ("Rare: low blood counts, anaphylaxis") passes
    that qualifier to every item in it -- splitting on the comma alone would
    quietly turn a rare reaction into an unqualified one.
    """
    if not adr_text:
        return []
    effects: list[dict] = []
    for sentence in re.split(r"(?<=[.])\s+(?=[A-Z0-9])", adr_text):
        sentence = sentence.strip()
        if not sentence:
            continue
        qualifier = _LEADING_QUALIFIER.match(sentence)
        inherited = qualifier.group(1).lower() if qualifier else None
        if inherited in ("infrequent", "less common"):
            inherited = "uncommon"
        elif inherited == "very rare":
            inherited = "rare"
        body = sentence[qualifier.end():] if qualifier else sentence
        for item in _split_adr_items(body):
            if _ADR_CONTINUATION.match(item) and effects:
                # Put the clause back on the reaction it belongs to.
                effects[-1]["effect"] += f", {item}"
                continue
            serious = bool(_ADR_SERIOUS.search(item))
            frequency = _adr_frequency(item, inherited)
            item = _BARE_FREQUENCY_BRACKET.sub("", item).strip(" .,")
            if not item:
                continue
            effects.append({
                "effect": item[0].upper() + item[1:],
                "frequency": frequency,
                "serious": serious,
                "rank": 0 if serious else _ADR_RANK.get(frequency, 3),
                "drug": drug,
                "source": source,
                "verbatim": sentence,
            })
    return effects


def get_adverse_effect_lists(
    cur: psycopg.Cursor, unique_ingredients: dict[str, dict]
) -> tuple[list[dict], list[str]]:
    """Ranked reactions for the prescribed drugs, and who has no list at all.

    The ADR cards only cover ATC groups A01 to A07, so most prescriptions will
    have drugs with no list here. Those are named, not left out: an empty tidy
    list reads as "no reactions", which is the opposite of the truth.
    """
    if not table_exists(cur, "atc_safety_cards"):
        return [], [u["generic_name"] for u in unique_ingredients.values()]

    by_code = {
        u.get("primary_atc"): u for u in unique_ingredients.values() if u.get("primary_atc")
    }
    effects: list[dict] = []
    covered: set[str] = set()
    if by_code:
        cur.execute(
            """
            SELECT atc_code, drug_name, adrs, source_document
            FROM atc_safety_cards
            WHERE atc_code = ANY(%s) AND adrs IS NOT NULL
            ORDER BY atc_code, drug_name
            """,
            (list(by_code.keys()),),
        )
        seen: dict[tuple[str, str], dict] = {}
        for code, card_name, adrs, doc in cur.fetchall():
            drug = by_code[code]["generic_name"]
            covered.add(drug)
            for effect in extract_adverse_effects(adrs, drug, f"{card_name} - {doc}"):
                # A drug's oral and injection cards overlap. "Acute dystonia" and
                # "Acute dystonia (young patients)" are one reaction, so they are
                # matched on the text without its bracket and the more specific
                # wording is the one kept.
                plain = re.sub(r"\s*\([^)]*\)", "", effect["effect"]).strip().lower()
                key = (drug, plain)
                if key in seen:
                    held = seen[key]
                    if len(effect["effect"]) > len(held["effect"]):
                        held["effect"] = effect["effect"]
                        held["verbatim"] = effect["verbatim"]
                    continue
                seen[key] = effect
                effects.append(effect)

    effects.sort(key=lambda e: (e["rank"], e["drug"], e["effect"]))
    no_list = sorted(
        u["generic_name"] for u in unique_ingredients.values()
        if u["generic_name"] not in covered
    )
    return effects, no_list


def evaluate_phase6_registries(
    cur: psycopg.Cursor,
    unique_ingredients: dict[str, dict],
    patient_context: PatientContext | None,
) -> tuple[dict, set[str]]:
    ing_ids = list(unique_ingredients.keys())
    cited_refs: set[str] = set()
    pctx = patient_context or PatientContext()

    organ_map: dict[str, list[dict]] = {org: [] for org in ALL_ORGAN_SYSTEMS}
    renal_alerts: list[dict] = []
    renal_unverified_drugs: list[dict] = []
    pulmonary_alerts: list[dict] = []
    pregnancy_alerts: list[dict] = []
    qt_items: list[dict] = []
    serotonin_items: list[dict] = []

    if not ing_ids:
        return {
            "organ_toxicity_by_system": organ_map,
            "organ_actionable_by_system": {},
            "organ_reference_by_system": {},
            "renal_alerts": [],
            "renal_unverified_drugs": [],
            "qt_assessment": {
                "risk_tier": "NONE", "drug_count": 0, "known_count": 0,
                "possible_count": 0, "conditional_count": 0, "items": [],
                "guidance": "No QT-registry agents detected.",
            },
            "serotonin_assessment": {
                "risk_tier": "NONE", "drug_count": 0, "has_maoi": False,
                "items": [], "guidance": "No serotonergic registry agents detected.",
            },
            "pulmonary_alerts": [],
            "pregnancy_alerts": [],
        }, cited_refs

    # 1. Structured 8-Organ Toxicity Profiles
    if table_exists(cur, "ingredient_organ_toxicity"):
        registry_rows = fetch_registry_rows(
            cur,
            """
            SELECT
                o.ingredient_id, o.organ_system, o.risk_tier, o.subtype, o.mechanism,
                o.patient_modifiers, o.monitoring_guidance, o.evidence_source, o.ref_code,
                -- The CDSCO and NRCeS loaders pasted one label paragraph into
                -- every organ a keyword touched: 1,498 of 1,772 rows repeat a
                -- mechanism across systems. Such text describes no organ, so it
                -- is marked here and never presented as a mechanism.
                (SELECT COUNT(DISTINCT x.organ_system)
                   FROM ingredient_organ_toxicity x
                  WHERE x.ingredient_id = o.ingredient_id
                    AND x.mechanism = o.mechanism) > 1 AS mechanism_is_label_text
            FROM ingredient_organ_toxicity o
            WHERE o.ingredient_id = ANY(%s)
            """,
            ing_ids,
        )
        for (iid, organ, rtier, subtype, mech, mods, mon, esrc, rcode,
             generic_text) in registry_rows:
            u = unique_ingredients[iid]
            cited_refs.add(rcode)
            entry = {
                "ingredient_id": iid,
                "generic_name": u["generic_name"],
                "brands": sorted(set(u["brands"])),
                "organ_system": organ,
                "risk_tier": rtier,
                "subtype": subtype,
                "mechanism": repair_label_text(mech),
                "mechanism_is_label_text": bool(generic_text),
                "mechanism_points": split_clinical_list(mech, limit=8),
                "patient_modifiers": repair_label_text(mods),
                "monitoring_guidance": repair_label_text(mon),
                "evidence_source": esrc,
                "ref_code": rcode,
            }
            organ_map.setdefault(organ, []).append(entry)

            if organ == "PULMONARY":
                sev = "High" if rtier == "HIGH_ESTABLISHED" else ("Moderate" if rtier == "MODERATE_ESTABLISHED" else "Advisory")
                if pctx.has_asthma_copd and any(k in subtype.lower() for k in ("bronchospasm", "nerd", "respiratory depression")):
                    sev = "Contraindicated" if "beta-2" in subtype.lower() else "High"
                pulmonary_alerts.append({**entry, "severity": sev})

        for org in organ_map:
            organ_map[org].sort(key=lambda x: (ORGAN_RISK_ORDER.get(x["risk_tier"], 9), x["generic_name"]))

    # 2. Renal eGFR Threshold Checker
    if table_exists(cur, "ingredient_renal_thresholds"):
        registry_rows = fetch_registry_rows(
            cur,
            """
            SELECT
                ingredient_id, egfr_max_ml_min, severity, action_type,
                clinical_rationale, dosing_guidance, ref_code
            FROM ingredient_renal_thresholds
            WHERE ingredient_id = ANY(%s)
            ORDER BY ingredient_id, egfr_max_ml_min ASC
            """,
            ing_ids,
        )
        rules_by_ing: dict[str, list[tuple]] = {}
        for row in registry_rows:
            rules_by_ing.setdefault(row[0], []).append(row)

        for iid, rows in rules_by_ing.items():
            u = unique_ingredients[iid]
            if pctx.egfr is not None:
                matched = [r for r in rows if float(pctx.egfr) <= float(r[1])]
                if matched:
                    _, egfr_max, sev, act, rat, guide, rcode = matched[0]
                    cited_refs.add(rcode)
                    renal_alerts.append(
                        {
                            "ingredient_id": iid,
                            "generic_name": u["generic_name"],
                            "brands": sorted(set(u["brands"])),
                            "patient_egfr": float(pctx.egfr),
                            "threshold_egfr": float(egfr_max),
                            "severity": sev,
                            "action_type": act,
                            "clinical_rationale": rat,
                            "dosing_guidance": guide,
                            "ref_code": rcode,
                        }
                    )
            else:
                highest_cutoff = max(float(r[1]) for r in rows)
                renal_unverified_drugs.append(
                    {
                        "ingredient_id": iid,
                        "generic_name": u["generic_name"],
                        "brands": sorted(set(u["brands"])),
                        "requires_egfr_check_below": highest_cutoff,
                        "note": (
                            f"Patient eGFR not entered — {u['generic_name']} has renal dosing/avoidance "
                            f"thresholds at eGFR <= {highest_cutoff:g} mL/min/1.73m^2."
                        ),
                    }
                )
        renal_alerts.sort(key=lambda x: (SEVERITY_ORDER.get(x["severity"], 9), x["generic_name"]))

    # 3. Cumulative QT Prolongation & Serotonin Burden Checkers
    if table_exists(cur, "ingredient_qt_serotonin_registry"):
        registry_rows = fetch_registry_rows(
            cur,
            """
            SELECT
                ingredient_id, syndrome_type, risk_category, burden_weight,
                mechanism, clinical_guidance, ref_code
            FROM ingredient_qt_serotonin_registry
            WHERE ingredient_id = ANY(%s)
            ORDER BY burden_weight DESC, ingredient_id
            """,
            ing_ids,
        )
        for iid, syn_type, rcat, wt, mech, guide, rcode in registry_rows:
            u = unique_ingredients[iid]
            cited_refs.add(rcode)
            item = {
                "ingredient_id": iid,
                "generic_name": u["generic_name"],
                "brands": sorted(set(u["brands"])),
                "risk_category": rcat,
                "burden_weight": int(wt),
                "mechanism": mech,
                "clinical_guidance": guide,
                "ref_code": rcode,
            }
            if syn_type == "QT_PROLONGATION":
                qt_items.append(item)
            elif syn_type == "SEROTONIN_BURDEN":
                serotonin_items.append(item)

    known_qt = [x for x in qt_items if x["risk_category"] == "KNOWN_HIGH"]
    poss_qt = [x for x in qt_items if x["risk_category"] == "POSSIBLE_MODERATE"]
    cond_qt = [x for x in qt_items if x["risk_category"] == "CONDITIONAL"]
    hypokalemia = pctx.potassium_meq_l is not None and pctx.potassium_meq_l < 3.5

    if len(known_qt) >= 2 or (len(known_qt) >= 1 and (len(poss_qt) >= 1 or len(cond_qt) >= 1 or hypokalemia)):
        qt_tier = "HIGH"
        qt_guidance = (
            "Multiple QT-prolonging or electrolyte-depleting agents detected. Obtain baseline/follow-up ECG (QTc), "
            "maintain K+ >4.0 mEq/L and Mg2+ >2.0 mg/dL, and substitute non-QT alternatives where feasible."
        )
    elif len(known_qt) == 1 or len(poss_qt) >= 2:
        qt_tier = "MODERATE"
        qt_guidance = (
            "Established or multiple moderate QT-prolonging agents present. Verify baseline QTc, avoid adding further "
            "QT drugs, and monitor electrolytes."
        )
    elif len(qt_items) >= 1:
        qt_tier = "LOW_MONITOR"
        qt_guidance = "Single moderate or conditional QT-registry agent present; monitor if electrolyte loss or cardiac disease exists."
    else:
        qt_tier = "NONE"
        qt_guidance = "No agents from the structured QT registry identified in this regimen."

    maoi_sero = [x for x in serotonin_items if x["risk_category"] == "KNOWN_HIGH"]
    mod_sero = [x for x in serotonin_items if x["risk_category"] == "POSSIBLE_MODERATE"]
    cond_sero = [x for x in serotonin_items if x["risk_category"] == "CONDITIONAL"]

    if len(maoi_sero) >= 1 and len(serotonin_items) >= 2:
        sero_tier = "CRITICAL"
        sero_guidance = (
            "MAOI / Linezolid combined with another serotonergic agent carries a critical risk of life-threatening "
            "serotonin syndrome. Avoid combination or stop serotonergic agent with appropriate washout."
        )
    elif len(mod_sero) >= 2:
        sero_tier = "HIGH"
        sero_guidance = (
            "Multiple moderate-to-high serotonergic agents combined (e.g., SSRI/SNRI + tramadol or dual antidepressants). "
            "Substitute non-serotonergic alternative or closely monitor for clonus, hyperreflexia, agitation, and diaphoresis."
        )
    elif (len(mod_sero) == 1 and len(cond_sero) >= 1) or len(maoi_sero) == 1:
        sero_tier = "MODERATE"
        sero_guidance = (
            "Cumulative serotonergic burden present. Counsel patient on early serotonin toxicity signs and avoid adding OTC dextromethorphan or tramadol."
        )
    elif len(serotonin_items) >= 1:
        sero_tier = "LOW_MONITOR"
        sero_guidance = "Single serotonergic agent present; screen before adding additional serotonergic medications."
    else:
        sero_tier = "NONE"
        sero_guidance = "No agents from the structured serotonin burden registry identified."

    # 4. Pregnancy & Reproductive Risk Checker
    if table_exists(cur, "ingredient_pregnancy_risks"):
        registry_rows = fetch_registry_rows(
            cur,
            """
            SELECT
                ingredient_id, risk_level, trimester_scope, fetal_risk_summary,
                lactation_note, clinical_management, ref_code
            FROM ingredient_pregnancy_risks
            WHERE ingredient_id = ANY(%s)
            """,
            ing_ids,
        )
        preg_stat = (pctx.pregnancy_status or "Not applicable").strip().lower()
        for iid, rlevel, trim, fsum, lact, mgmt, rcode in registry_rows:
            u = unique_ingredients[iid]
            if preg_stat == "pregnant":
                cited_refs.add(rcode)
                sev = (
                    "Contraindicated" if rlevel == "CONTRAINDICATED_TERATOGEN"
                    else ("Major" if rlevel == "AVOID_TRIMESTER_SPECIFIC" else "Moderate")
                )
                pregnancy_alerts.append(
                    {
                        "ingredient_id": iid,
                        "generic_name": u["generic_name"],
                        "brands": sorted(set(u["brands"])),
                        "patient_pregnancy_status": pctx.pregnancy_status,
                        "severity": sev,
                        "risk_level": rlevel,
                        "trimester_scope": trim,
                        "fetal_risk_summary": fsum,
                        "lactation_note": lact,
                        "clinical_management": mgmt,
                        "ref_code": rcode,
                    }
                )
            elif preg_stat == "unknown" and rlevel in ("CONTRAINDICATED_TERATOGEN", "AVOID_TRIMESTER_SPECIFIC"):
                cited_refs.add(rcode)
                pregnancy_alerts.append(
                    {
                        "ingredient_id": iid,
                        "generic_name": u["generic_name"],
                        "brands": sorted(set(u["brands"])),
                        "patient_pregnancy_status": "Unknown (Verify Pregnancy Status)",
                        "severity": "Major",
                        "risk_level": rlevel,
                        "trimester_scope": trim,
                        "fetal_risk_summary": fsum,
                        "lactation_note": lact,
                        "clinical_management": f"Pregnancy status is UNKNOWN — confirm non-pregnant status before prescribing. {mgmt}",
                        "ref_code": rcode,
                    }
                )
        pregnancy_alerts.sort(key=lambda x: (SEVERITY_ORDER.get(x["severity"], 9), x["generic_name"]))

    organ_actionable, organ_reference = split_organ_findings(organ_map, pctx)

    return {
        "organ_toxicity_by_system": organ_map,
        "organ_actionable_by_system": organ_actionable,
        "organ_reference_by_system": organ_reference,
        "renal_alerts": renal_alerts,
        "renal_unverified_drugs": renal_unverified_drugs,
        "qt_assessment": {
            "risk_tier": qt_tier,
            "drug_count": len(qt_items),
            "known_count": len(known_qt),
            "possible_count": len(poss_qt),
            "conditional_count": len(cond_qt),
            "items": qt_items,
            "guidance": qt_guidance,
        },
        "serotonin_assessment": {
            "risk_tier": sero_tier,
            "drug_count": len(serotonin_items),
            "has_maoi": len(maoi_sero) > 0,
            "items": serotonin_items,
            "guidance": sero_guidance,
        },
        "pulmonary_alerts": pulmonary_alerts,
        "pregnancy_alerts": pregnancy_alerts,
    }, cited_refs


@app.get("/", include_in_schema=False)
def serve_ui():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="static/index.html not found")
    return FileResponse(index_file)


@app.get("/api/stats")
def get_stats(user: dict = Depends(current_user)):
    def safe_count(cur: psycopg.Cursor, tbl: str, where_sql: str = "") -> int:
        if not table_exists(cur, tbl):
            return 0
        cur.execute(f"SELECT COUNT(*) FROM {_safe_table(tbl)} {where_sql}")
        res = cur.fetchone()
        return int(res[0]) if res else 0

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM ingredients),
                    (SELECT COUNT(*) FROM drug_products),
                    (SELECT COUNT(*) FROM product_ingredients),
                    (SELECT COUNT(*) FROM who_atc_codes),
                    (SELECT COUNT(*) FROM drug_identifiers WHERE identifier_type = 'EKA_ID')
                """
            )
            row = cur.fetchone() or (0, 0, 0, 0, 0)
            return {
                "master_ingredients": row[0],
                "indian_brands": row[1],
                "composition_links": row[2],
                "who_atc_codes": row[3],
                "eka_ids": row[4],
                "clinical_profiles": safe_count(cur, "ingredient_clinical_metadata"),
                "ddi_rules": safe_count(cur, "ddi_evidence_rules"),
                "nice_rules": safe_count(cur, "nice_review_rules"),
                "molecular_targets": safe_count(cur, "biological_targets", "WHERE is_human = TRUE"),
                "target_actions": safe_count(cur, "ingredient_target_actions"),
                "reactome_pathways": safe_count(cur, "biological_pathways"),
                "organ_toxicity_rows": safe_count(cur, "ingredient_organ_toxicity"),
                "renal_rules": safe_count(cur, "ingredient_renal_thresholds"),
                "qt_serotonin_entries": safe_count(cur, "ingredient_qt_serotonin_registry"),
                "pregnancy_rules": safe_count(cur, "ingredient_pregnancy_risks"),
            }


@app.get("/api/products/{product_id}")
def get_single_product(product_id: str, user: dict = Depends(current_user)):
    with get_conn() as conn:
        with conn.cursor() as cur:
            detail = get_product_detail(cur, product_id)
    if not detail:
        raise HTTPException(status_code=404, detail="Product not found")
    return detail

@app.get("/api/predict-medicine")
def predict_medicine_prefix(
    q: str = Query(..., min_length=1, max_length=80),
    limit: int = Query(25, ge=1, le=50),
    user: dict = Depends(current_user),
):
    prefix = q.strip()
    if not prefix:
        return {"query": q, "predictions": []}

    like_prefix = f"{prefix}%"
    # One letter is inside almost every name, so there it means "starts with".
    like_contains = like_prefix if len(prefix) == 1 else f"%{prefix}%"

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    p.product_id,
                    p.brand_name::text,
                    COALESCE(p.manufacturer, 'Unknown') AS manufacturer,
                    COALESCE(p.dosage_form, p.product_type, 'Unknown') AS dosage_form,
                    COALESCE(
                        STRING_AGG(
                            DISTINCT TRIM(
                                i.generic_name::text || ' ' ||
                                COALESCE(
                                    TRIM(TRAILING '.' FROM TRIM(TRAILING '0' FROM pi.strength_value::text)) ||
                                    CASE WHEN COALESCE(pi.strength_unit, '') <> '' THEN ' ' || pi.strength_unit ELSE '' END,
                                    ''
                                )
                            ),
                            ' + '
                        ),
                        ''
                    ) AS full_composition,
                    CASE
                        WHEN LOWER(p.brand_name::text) = LOWER(%s) THEN 1
                        WHEN p.brand_name::text ILIKE %s THEN 2
                        WHEN EXISTS (
                            SELECT 1 FROM product_ingredients pi2
                            JOIN ingredients i2 ON i2.ingredient_id = pi2.ingredient_id
                            WHERE pi2.product_id = p.product_id AND i2.generic_name::text ILIKE %s
                        ) THEN 3
                        ELSE 4
                    END AS rank_tier
                FROM drug_products p
                LEFT JOIN product_ingredients pi ON pi.product_id = p.product_id AND pi.is_active = TRUE
                LEFT JOIN ingredients i ON i.ingredient_id = pi.ingredient_id
                WHERE p.brand_name::text ILIKE %s
                   OR EXISTS (
                        SELECT 1 FROM product_ingredients pi3
                        JOIN ingredients i3 ON i3.ingredient_id = pi3.ingredient_id
                        WHERE pi3.product_id = p.product_id AND i3.generic_name::text ILIKE %s
                   )
                GROUP BY p.product_id, p.brand_name, p.manufacturer, p.dosage_form, p.product_type
                ORDER BY rank_tier ASC, LENGTH(p.brand_name::text) ASC, p.brand_name ASC
                LIMIT %s
                """,
                (prefix, like_prefix, like_prefix, like_contains, like_contains, limit),
            )
            rows = cur.fetchall()

    predictions = [
        {
            "product_id": r[0],
            "brand_name": r[1],
            "manufacturer": r[2],
            "dosage_form": r[3],
            "full_composition": r[4],
        }
        for r in rows
    ]
    return {"query": prefix, "predictions": predictions}

@app.get("/api/search")
def search_medicines(
    q: str = Query(..., min_length=2, description="Medicine brand name, chemical salt, or WHO ATC code"),
    mode: Literal["brand", "composition"] = Query("brand"),
    live_sync: bool = Query(
        config.LIVE_SYNC_DEFAULT,
        description="Fetch from Eka Care if not found locally. Off by default in production.",
    ),
    force_sync: bool = Query(False, description="Force live Eka Care fetch before searching local DB"),
    limit: int = Query(15, ge=1, le=100),
    user: dict = Depends(current_user),
):
    query = q.strip()
    if len(query) < 2:
        raise HTTPException(status_code=400, detail="Query must be at least 2 characters.")

    live_sync_triggered = False
    live_sync_added = 0
    live_sync_links = 0
    live_sync_error = None

    if force_sync:
        live_sync_triggered = True
        try:
            live_sync_added, live_sync_links = sync_eka_search_to_db(query, limit=25, verbose=False)
        except Exception as exc:
         raise HTTPException(
        status_code=502,
        detail=f"AI clinical brief error: {type(exc).__name__}: {exc}",
    )

    def run_local():
        with get_conn() as conn:
            with conn.cursor() as cur:
                if mode == "brand":
                    candidates = find_brand_candidates(cur, query, limit=limit)
                    if not candidates:
                        return None, [], []
                    top = candidates[0]
                    primary = get_product_detail(cur, top["product_id"], top["match_score"])
                    return primary, candidates[1:], []
                comp_rows = query_by_composition(cur, query, limit=max(limit, 30))
                return None, [], comp_rows

    primary_brand, other_variants, comp_matches = run_local()

    if not primary_brand and not comp_matches and live_sync and not force_sync:
        live_sync_triggered = True
        try:
            live_sync_added, live_sync_links = sync_eka_search_to_db(query, limit=25, verbose=False)
            if live_sync_added > 0 or live_sync_links > 0:
                primary_brand, other_variants, comp_matches = run_local()
        except Exception as exc:
            live_sync_error = str(exc)

    return {
        "query": query,
        "mode": mode,
        "live_sync_triggered": live_sync_triggered,
        "live_sync_added": live_sync_added,
        "live_sync_links": live_sync_links,
        "live_sync_error": live_sync_error,
        "primary_brand": primary_brand,
        "other_variants": other_variants,
        "composition_matches": comp_matches,
    }


def audit_prescription(body: PrescriptionAuditRequest):
    cleaned_inputs = [m.strip() for m in body.medicines if m and len(m.strip()) >= 2]
    if not cleaned_inputs:
        raise HTTPException(status_code=400, detail="Provide at least one valid medicine name (2+ characters).")
    if len(cleaned_inputs) > 30:
        raise HTTPException(status_code=400, detail="Maximum 30 medicines per prescription audit.")

    resolved_medicines: list[dict] = []
    unresolved_medicines: list[str] = []
    unresolved_suggestions: dict[str, list[str]] = {}
    assumed_matches: list[dict] = []
    sync_errors: list[dict] = []
    unique_ingredients: dict[str, dict] = {}
    synced_from_eka: list[str] = []

    with get_conn() as conn:
        with conn.cursor() as cur:
            refs_map = get_scientific_references_map(cur)
            checks_skipped = clinical_coverage(cur)

            # 1. Resolve each prescribed medicine to brand + active composition
            # Two different products can share a brand name, so keep every confirmed
            # item per name and use them up in order instead of letting one overwrite.
            confirmed_map: dict[str, list[ConfirmedItem]] = {}
            for ci in body.confirmed_items or []:
                if ci.name.strip():
                    confirmed_map.setdefault(ci.name.strip().lower(), []).append(ci)
            for raw_name in cleaned_inputs:
                queue = confirmed_map.get(raw_name.lower())
                if queue:
                    # The doctor confirmed this exact item: use it, never re-guess.
                    confirmed = queue.pop(0) if len(queue) > 1 else queue[0]
                    if confirmed.kind == "brand" and confirmed.product_id:
                        detail = get_product_detail(cur, confirmed.product_id, 1.0)
                    else:
                        detail = resolve_generic_exact(cur, raw_name)
                    match = {"match_type": "confirmed", "suggestions": [], "note": None}
                else:
                    detail, match = resolve_typed_medicine(cur, raw_name)

                    if not detail and body.live_sync:
                        try:
                            added_b, added_l = sync_eka_search_to_db(raw_name, limit=15, verbose=False)
                            if added_b > 0 or added_l > 0:
                                synced_from_eka.append(raw_name)
                                detail, match = resolve_typed_medicine(cur, raw_name)
                        except Exception as exc:
                            # A swallowed failure here makes the medicine look simply
                            # unknown, hiding that the lookup itself broke. Report it.
                            logger.warning("Eka live sync failed for %r: %s", raw_name, exc, exc_info=True)
                            sync_errors.append({
                                "medicine": raw_name,
                                "error": f"{type(exc).__name__}: {exc}"[:200],
                            })

                if not detail or not detail["composition"]:
                    # A product with no ingredients on file cannot be checked either.
                    unresolved_medicines.append(raw_name)
                    if match["suggestions"]:
                        unresolved_suggestions[raw_name] = match["suggestions"]
                    continue
                if match["note"]:
                    assumed_matches.append({"input": raw_name, "note": match["note"]})

                resolved_medicines.append(
                    {
                        "input_query": raw_name,
                        "product_id": detail["product_id"],
                        "brand_name": detail["brand_name"],
                        "manufacturer": detail["manufacturer"],
                        "dosage_form": detail["dosage_form"],
                        "is_systemic": detail["is_systemic"],
                        "match_score": detail["match_score"],
                        "match_type": match["match_type"],
                        "composition": [
                            {
                                "ingredient_id": c["ingredient_id"],
                                "generic_name": c["generic_name"],
                                "strength_display": c["strength_display"],
                                "basis": c["basis"],
                                "atc_code": c["atc_code"],
                                "atc_class": c["atc_class"],
                                "is_nti": c["is_nti"],
                                "pk_mechanisms": c["pk_mechanisms"],
                                "molecular_targets": c.get("molecular_targets", []),
                            }
                            for c in detail["composition"]
                        ],
                    }
                )

                gen_prof = detail.get("clinical_summary", {}).get("generic_profile") or {}
                for c in detail["composition"]:
                    iid = c["ingredient_id"]
                    clin = c.get("clinical") or {}
                    if iid not in unique_ingredients:
                        unique_ingredients[iid] = {
                            "ingredient_id": iid,
                            "generic_name": c["generic_name"],
                            "primary_atc": c["atc_code"],
                            "atc_class": c["atc_class"],
                            "is_systemic": detail["is_systemic"],
                            "is_nti": c["is_nti"],
                            "pk_mechanisms": c["pk_mechanisms"],
                            "molecular_targets": c.get("molecular_targets", []),
                            "occurrences": 0,
                            "brands": [],
                            "strength_totals": {},
                            "nrces_contraindication": clin.get("contraindication") or gen_prof.get("contraindication"),
                            "nrces_toxicity": clin.get("toxicity"),
                            "nrces_interactions_text": clin.get("drug_interactions") or gen_prof.get("drug_interactions"),
                            "nrces_indication": clin.get("indication") or gen_prof.get("indication"),
                        }

                    entry = unique_ingredients[iid]
                    entry["occurrences"] += 1
                    entry["brands"].append(detail["brand_name"])
                    if detail["is_systemic"]:
                        entry["is_systemic"] = True
                    if c.get("strength_numeric") is not None and c.get("strength_unit"):
                        unit = c["strength_unit"]
                        prev = entry["strength_totals"].get(unit, Decimal("0"))
                        entry["strength_totals"][unit] = prev + Decimal(str(c["strength_numeric"]))

            ing_ids = list(unique_ingredients.keys())

            # 2. Query Evidence-Graded DDIs (Phase 2: Scheife et al. 2015 + ICH M12)
            ddi_alerts: list[dict] = []
            suppressed_theoretical_count = 0
            structured_ddi_pairs: set[tuple[str, str]] = set()

            if len(ing_ids) >= 2 and table_exists(cur, "ddi_evidence_rules"):
                stands_for: dict[str, list[str]] = {}
                for iid, equivalents in get_moiety_equivalents(cur, ing_ids).items():
                    for eq in equivalents:
                        stands_for.setdefault(eq, []).append(iid)
                rule_ids = sorted(stands_for)
                cur.execute(
                    """
                    SELECT
                        r.ddi_id, r.ingredient_a_id, r.ingredient_b_id, r.object_role, r.pathway_or_class,
                        r.severity, r.evidence_grade, r.evidence_basis, r.actionability,
                        r.expected_effect, r.clinical_management, r.ref_code
                    FROM ddi_evidence_rules r
                    WHERE r.ingredient_a_id = ANY(%s)
                      AND r.ingredient_b_id = ANY(%s)
                      AND r.ingredient_a_id <> r.ingredient_b_id
                    """,
                    (rule_ids, rule_ids),
                )
                ddi_rows = []
                own_pairs: set[tuple[str, str]] = set()
                for row in cur.fetchall():
                    for id_a in stands_for[row[1]]:
                        for id_b in stands_for[row[2]]:
                            if id_a == id_b:
                                continue
                            own = (id_a, id_b) == (row[1], row[2])
                            if own:
                                own_pairs.add((min(id_a, id_b), max(id_a, id_b)))
                            ddi_rows.append((own, (row[0], id_a, id_b, *row[3:])))
                seen_rules: set[tuple] = set()
                kept_rows = []
                for own, row in ddi_rows:
                    pair = (min(row[1], row[2]), max(row[1], row[2]))
                    # A rule written for the exact salts prescribed beats one borrowed from a sibling salt.
                    rule_key = (pair, row[4], row[5])
                    if (not own and pair in own_pairs) or rule_key in seen_rules:
                        continue
                    seen_rules.add(rule_key)
                    kept_rows.append(row)
                for (
                    ddi_id, id_a, id_b, obj_role, pathway_cls, severity,
                    ev_grade, ev_basis, actionability, effect, mgmt, ref_code
                ) in kept_rows:
                    structured_ddi_pairs.add((id_a, id_b) if id_a < id_b else (id_b, id_a))
                    if ev_grade == "Theoretical" and not body.include_theoretical:
                        suppressed_theoretical_count += 1
                        continue
                    ing_a, ing_b = unique_ingredients[id_a], unique_ingredients[id_b]
                    ddi_alerts.append(
                        {
                            "ddi_id": ddi_id,
                            "drug_a": ing_a["generic_name"],
                            "drug_b": ing_b["generic_name"],
                            "drug_a_brands": sorted(set(ing_a["brands"])),
                            "drug_b_brands": sorted(set(ing_b["brands"])),
                            "object_role": obj_role,
                            "pathway_or_class": pathway_cls,
                            "severity": severity,
                            "evidence_grade": ev_grade,
                            "evidence_basis": ev_basis,
                            "actionability": actionability,
                            "expected_effect": effect,
                            "clinical_management": mgmt,
                            "ref_code": ref_code,
                        }
                    )
                ddi_alerts.sort(
                    key=lambda x: (
                        SEVERITY_ORDER.get(x["severity"], 9),
                        EVIDENCE_ORDER.get(x["evidence_grade"], 9),
                        x["drug_a"],
                    )
                )

            # 3. Evaluate NICE NG5, ChEMBL 37 Targets & Phase 6 Registries
            nice_alerts = evaluate_nice_rules(cur, unique_ingredients)
            shared_targets, shared_pathways = compute_shared_targets_and_pathways(unique_ingredients)
            prodrug_map = get_prodrug_map(cur, list(unique_ingredients.keys()))
            pathway_crossings = find_pathway_crossings(unique_ingredients, ddi_alerts, prodrug_map)
            pathway_load = shared_pathway_load(unique_ingredients)
            pk_profiles = get_pk_profiles(cur, list(unique_ingredients.keys()))
            adverse_effects_ranked, adr_no_list = get_adverse_effect_lists(
                cur, unique_ingredients
            )
            molecular_targets_by_ingredient = [
                {
                    "ingredient_id": u["ingredient_id"],
                    "generic_name": u["generic_name"],
                    "brands": sorted(set(u["brands"])),
                    "targets": u.get("molecular_targets", []),
                }
                for u in sorted(unique_ingredients.values(), key=lambda x: x["generic_name"])
                if u.get("molecular_targets")
            ]
            total_molecular_targets = sum(len(x["targets"]) for x in molecular_targets_by_ingredient)

            phase6_registries, phase6_refs = evaluate_phase6_registries(cur, unique_ingredients, body.patient_context)
            allergy = evaluate_allergies(cur, unique_ingredients, body.patient_context)

            coverage = find_coverage_gaps(cur, unique_ingredients, structured_ddi_pairs, body.patient_context)

            # 4. Supplemental NRCeS Safety Profiles & NTI Summary
            nrces_interaction_mentions = scan_nrces_interaction_mentions(unique_ingredients, structured_ddi_pairs)
            nrces_safety_profiles = [
                {
                    "ingredient_id": u["ingredient_id"],
                    "generic_name": u["generic_name"],
                    "brands": sorted(set(u["brands"])),
                    "indication": repair_label_text(u["nrces_indication"]),
                    "contraindication": repair_label_text(u["nrces_contraindication"]),
                    "toxicity": repair_label_text(u["nrces_toxicity"]),
                    "drug_interactions": repair_label_text(u["nrces_interactions_text"]),
                    # The same prose as separate points, for the screen. The
                    # full text above stays, so nothing is lost by reading it
                    # as a list instead of a wall of red.
                    "contraindication_items": split_clinical_list(u["nrces_contraindication"]),
                    "toxicity_items": split_clinical_list(u["nrces_toxicity"]),
                }
                for u in unique_ingredients.values()
                if any((u["nrces_contraindication"], u["nrces_toxicity"], u["nrces_interactions_text"]))
            ]
            nti_drugs = [
                {
                    "ingredient_id": u["ingredient_id"],
                    "generic_name": u["generic_name"],
                    "brands": sorted(set(u["brands"])),
                    "pathways": [
                        f"{m['pathway_name']} {m['role']} ({m['potency_or_class']})"
                        for m in u["pk_mechanisms"]
                    ],
                }
                for u in unique_ingredients.values()
                if u["is_nti"]
            ]

            # 5. Collect All Cited Scientific References
            cited_codes: set[str] = (
                {d["ref_code"] for d in ddi_alerts}
                | {n["ref_code"] for n in nice_alerts}
                | phase6_refs
            )
            for u in unique_ingredients.values():
                for m in u["pk_mechanisms"]:
                    if m.get("ref_code"):
                        cited_codes.add(m["ref_code"])
                for t in u.get("molecular_targets") or []:
                    if t.get("ref_code"):
                        cited_codes.add(t["ref_code"])
            references_cited = [refs_map[c] for c in sorted(cited_codes) if c in refs_map]

    # 6. Compute Overall Risk Tier
    contra_cnt = sum(1 for d in ddi_alerts if d["severity"] == "Contraindicated")
    major_cnt = sum(1 for d in ddi_alerts if d["severity"] == "Major")
    moderate_ddi_cnt = sum(1 for d in ddi_alerts if d["severity"] == "Moderate")
    nice_high_cnt = sum(1 for n in nice_alerts if n["severity"] == "High")
    nice_mod_cnt = sum(1 for n in nice_alerts if n["severity"] == "Moderate")

    renal_contra = sum(1 for r in phase6_registries["renal_alerts"] if r["severity"] == "Contraindicated")
    renal_major = sum(1 for r in phase6_registries["renal_alerts"] if r["severity"] == "Major")
    preg_contra = sum(1 for p in phase6_registries["pregnancy_alerts"] if p["severity"] == "Contraindicated")
    preg_major = sum(1 for p in phase6_registries["pregnancy_alerts"] if p["severity"] == "Major")
    pulm_contra = sum(1 for p in phase6_registries["pulmonary_alerts"] if p["severity"] == "Contraindicated")
    qt_tier = phase6_registries["qt_assessment"]["risk_tier"]
    sero_tier = phase6_registries["serotonin_assessment"]["risk_tier"]
    flagged_organ_systems = sum(1 for rows in phase6_registries["organ_actionable_by_system"].values() if rows)
    organ_reference_systems = sum(1 for rows in phase6_registries["organ_reference_by_system"].values() if rows)

    allergy_direct = sum(1 for a in allergy["alerts"] if a["kind"] == "direct")
    allergy_cross = sum(1 for a in allergy["alerts"] if a["kind"] == "cross_class")
    allergy_excipient = sum(1 for a in allergy["alerts"] if a["kind"] == "excipient")

    allergy_excipient_contra = sum(
        1 for a in allergy["alerts"]
        if a["kind"] == "excipient" and a["severity"] == "Contraindicated"
    )

    # A drug from a class the patient reacted to is as serious as a
    # contraindicated interaction, so it raises the overall tier the same way.
    # So does an excipient the label itself calls contraindicated: a peanut
    # allergy against an arachis oil enema is not a lesser finding.
    if (contra_cnt > 0 or renal_contra > 0 or preg_contra > 0 or pulm_contra > 0
            or sero_tier == "CRITICAL" or allergy_direct > 0
            or allergy_excipient_contra > 0):
        overall_risk = "CRITICAL"
    elif major_cnt > 0 or nice_high_cnt > 0 or renal_major > 0 or preg_major > 0 or qt_tier == "HIGH" or sero_tier == "HIGH":
        overall_risk = "HIGH"
    elif (
        moderate_ddi_cnt > 0
        or nice_mod_cnt > 0
        or qt_tier == "MODERATE"
        or sero_tier == "MODERATE"
        or phase6_registries["renal_alerts"]
        or phase6_registries["pregnancy_alerts"]
    ):
        overall_risk = "MODERATE"
    else:
        # Not "LOW": ARPA's tables list known dangers only, so nothing firing means
        # no rule matched. It is not evidence that the combination is safe.
        overall_risk = "NO_RULE_MATCHED"

    if not unique_ingredients:
        # Nothing could be resolved, so nothing was checked. Reporting "LOW" here
        # reads as "this prescription is safe", which is the opposite of the truth.
        overall_risk = "NOT_ASSESSED"

    active_ingredient_inventory = [
        {
            "ingredient_id": u["ingredient_id"],
            "generic_name": u["generic_name"],
            "primary_atc": u["primary_atc"],
            "atc_class": u["atc_class"],
            "occurrences": u["occurrences"],
            "is_duplicate": u["occurrences"] >= 2,
            "brands": u["brands"],
            "combined_unit_strength": ", ".join(
                f"{fmt_num(v)} {unit}" for unit, v in u["strength_totals"].items()
            ) or "—",
            "is_nti": u["is_nti"],
            "pk_mechanisms": u["pk_mechanisms"],
            "molecular_targets": u.get("molecular_targets", []),
        }
        for u in sorted(
            unique_ingredients.values(),
            key=lambda x: (-int(x["occurrences"] >= 2), -int(x["is_nti"]), x["generic_name"]),
        )
    ]

    result = {
        "overall_risk": overall_risk,
        "summary": {
            "submitted_count": len(cleaned_inputs),
            "resolved_brands": len(resolved_medicines),
            "unresolved_count": len(unresolved_medicines),
            "ddi_pairs_total": coverage["pairs_total"],
            "ddi_pairs_without_rule": len(coverage["pairs_without_rule"]),
            "checks_skipped_count": len(checks_skipped),
            "sync_error_count": len(sync_errors),
            "unique_active_ingredients": len(unique_ingredients),
            "contraindicated_ddis": contra_cnt,
            "major_ddis": major_cnt,
            "moderate_ddis": moderate_ddi_cnt,
            "suppressed_theoretical_ddis": suppressed_theoretical_count,
            "nice_high_alerts": nice_high_cnt,
            "nice_moderate_alerts": nice_mod_cnt,
            "nice_total_alerts": len(nice_alerts),
            "nti_drug_count": len(nti_drugs),
            "nrces_cross_mentions": len(nrces_interaction_mentions),
            "molecular_targets_count": total_molecular_targets,
            "shared_target_overlaps": len(shared_targets),
            "shared_reactome_pathways": len(shared_pathways),
            "allergy_alerts": allergy_direct,
            "allergy_cross_class_alerts": allergy_cross,
            "allergy_excipient_alerts": allergy_excipient,
            "allergy_terms_not_understood": len(allergy["unmatched_terms"]),
            "renal_alerts": len(phase6_registries["renal_alerts"]),
            "qt_risk_tier": qt_tier,
            "serotonin_risk_tier": sero_tier,
            "pulmonary_alerts": len(phase6_registries["pulmonary_alerts"]),
            "pregnancy_alerts": len(phase6_registries["pregnancy_alerts"]),
            "organ_systems_flagged": flagged_organ_systems,
            "organ_systems_reference_only": organ_reference_systems,
        },
        "checks_skipped": checks_skipped,
        "coverage": coverage,
        "allergy": allergy,
        "assumed_matches": assumed_matches,
        "synced_from_eka": synced_from_eka,
        "sync_errors": sync_errors,
        "resolved_medicines": resolved_medicines,
        "unresolved_medicines": unresolved_medicines,
        "unresolved_suggestions": unresolved_suggestions,
        "active_ingredient_inventory": active_ingredient_inventory,
        "nti_drugs": nti_drugs,
        "ddi_alerts": ddi_alerts,
        "nice_alerts": nice_alerts,
        "molecular_targets_by_ingredient": molecular_targets_by_ingredient,
        "shared_targets": shared_targets,
        "shared_pathways": shared_pathways,
        # Mechanism-level findings: one drug blocks or induces a pathway another
        # one depends on. Marked mechanistic, and flagged where a written rule
        # already covers the pair.
        "pathway_crossings": pathway_crossings,
        "shared_pathway_load": pathway_load,
        "pk_profiles": pk_profiles,
        "phase6_registries": phase6_registries,
        "nrces_interaction_mentions": nrces_interaction_mentions,
        "nrces_safety_profiles": nrces_safety_profiles,
        # Reactions as separate, ranked items instead of a paragraph. Reformatted
        # only: each keeps the sentence it came from, and the drugs with no list
        # are named rather than silently left out.
        "adverse_effects_ranked": adverse_effects_ranked,
        "adverse_effects_no_list": adr_no_list,
        "references_cited": references_cited,
    }
    result["risk_scores"] = score_audit(result, body.patient_context)
    return result


@app.post("/api/audit-prescription")
def audit_prescription_route(
    body: PrescriptionAuditRequest,
    request: Request,
    user: dict = Depends(current_user),
):
    """The HTTP route. audit_prescription() above stays a plain function so the
    regression scripts can call it directly without a web request.

    Everything this adds is about being able to answer, later, exactly what was
    shown to whom and by which version of the rules."""
    started = time.perf_counter()
    result = audit_prescription(body)
    duration_ms = int((time.perf_counter() - started) * 1000)

    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                version = ruleset.current(cur)
                result["ruleset_version"] = version
                result["audited_at"] = datetime.now(timezone.utc).isoformat()
                summary = result.get("summary") or {}
                cur.execute(
                    """
                    INSERT INTO audit_log (
                        user_id, clinic_id, ruleset_version, medicines_in,
                        confirmed_items, patient_context, overall_risk,
                        resolved_count, unresolved_count, alert_counts,
                        checks_skipped, duration_ms, response_payload
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (
                        None if user.get("user_id") == "demo" else user.get("user_id"),
                        user.get("clinic_id"),
                        version,
                        body.medicines,
                        Json([ci.model_dump() for ci in (body.confirmed_items or [])]),
                        Json(body.patient_context.model_dump() if body.patient_context else None),
                        result.get("overall_risk"),
                        summary.get("resolved_brands"),
                        summary.get("unresolved_count"),
                        Json({k: v for k, v in summary.items() if k.endswith("_count")
                              or k.endswith("_total")}),
                        Json(result.get("checks_skipped")),
                        duration_ms,
                        Json(result),
                    ),
                )
    except Exception as exc:  # noqa: BLE001
        # A failure to write the audit row must not deny a prescriber their
        # clinical result -- but it is never silent, because an audit gap is a
        # compliance problem in its own right.
        logger.error("audit_log write failed: %s", exc, exc_info=True)
        result.setdefault("warnings", []).append(
            "This audit was not recorded in the audit log."
        )
        if "ruleset_version" not in result:
            result["ruleset_version"] = "unknown"

    logger.info(
        "audit complete risk=%s meds=%d duration_ms=%d",
        result.get("overall_risk"), len(body.medicines), duration_ms,
        extra={"user_id": user.get("user_id"),
               "ruleset_version": result.get("ruleset_version"),
               "duration_ms": duration_ms},
    )
    return result


@app.get("/api/products/{product_id}/substitutes")
def get_substitutes(product_id: str, limit: int = Query(25, ge=1, le=100),
                    user: dict = Depends(current_user)):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT brand_name::text, COALESCE(dosage_form, product_type, 'Unknown') FROM drug_products WHERE product_id = %s",
                (product_id,),
            )
            target = cur.fetchone()
            if not target:
                raise HTTPException(status_code=404, detail="Product not found")

            cur.execute(
                """
                WITH sigs AS (
                    SELECT
                        pi.product_id,
                        ARRAY_AGG(
                            pi.ingredient_id || ':' ||
                            TRIM(TRAILING '.' FROM TRIM(TRAILING '0' FROM pi.strength_value::text)) || ':' ||
                            LOWER(pi.strength_unit)
                            ORDER BY pi.ingredient_id, pi.strength_value
                        ) AS comp_sig
                    FROM product_ingredients pi
                    WHERE pi.is_active = TRUE
                    GROUP BY pi.product_id
                ),
                target_sig AS (
                    SELECT comp_sig FROM sigs WHERE product_id = %s
                )
                SELECT
                    p.product_id, p.brand_name::text, COALESCE(p.manufacturer, 'Unknown'),
                    COALESCE(p.dosage_form, p.product_type, 'Unknown'), p.pack_size
                FROM sigs s
                JOIN target_sig t ON s.comp_sig = t.comp_sig
                JOIN drug_products p ON p.product_id = s.product_id
                WHERE p.product_id <> %s
                ORDER BY p.brand_name
                LIMIT %s;
                """,
                (product_id, product_id, limit),
            )
            subs = [
                {
                    "product_id": r[0],
                    "brand_name": r[1],
                    "manufacturer": r[2],
                    "dosage_form": r[3],
                    "pack_size": r[4],
                }
                for r in cur.fetchall()
            ]
    return {
        "product_id": product_id,
        "brand_name": target[0],
        "dosage_form": target[1],
        "substitute_count": len(subs),
        "substitutes": subs,
    }


class AiSummaryRequest(BaseModel):
    category: Literal["ddi", "adr", "organ", "enzyme", "pk", "param"]
    audit_payload: dict = Field(default_factory=dict)


class ClinicalBriefSchema(BaseModel):
    severity: str
    why: str
    suggested_step: str
    monitoring_plan: str
    evidence_source: str


AI_BRIEF_BUDGET = 5500  # characters of audit JSON the model is given


def trim_audit_payload(payload: dict, budget: int = AI_BRIEF_BUDGET) -> tuple[str, int]:
    """Shrink the audit payload to fit the model's budget WITHOUT cutting the JSON.

    Slicing the serialised JSON at a byte count (the previous behaviour) hands the
    model a truncated, invalid document: alerts disappear with no trace and the
    model can then report that nothing was triggered. Here whole list items are
    dropped from the longest list instead, and the number dropped is returned so
    the caller — and the model — can say the brief is partial.
    """
    def dump(obj: dict) -> str:
        return json.dumps(obj, default=str)

    text = dump(payload)
    if len(text) <= budget:
        return text, 0

    trimmed = json.loads(dump(payload))  # deep copy via the same serialisation
    omitted = 0
    while len(text) > budget:
        lists = [(k, v) for k, v in trimmed.items() if isinstance(v, list) and v]
        if not lists:
            break
        key, longest = max(lists, key=lambda kv: len(kv[1]))
        longest.pop()
        omitted += 1
        trimmed[key] = longest
        text = dump(trimmed)

    if len(text) > budget:  # nothing left to drop: a single huge field
        trimmed = {k: v for k, v in trimmed.items() if not isinstance(v, (dict, list))}
        text = dump(trimmed)
    return text, omitted


@app.post("/api/ai-clinical-brief")
def generate_ai_clinical_brief(body: AiSummaryRequest, user: dict = Depends(current_user)):
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="GEMINI_API_KEY not set in environment (.env)",
        )

    compact_payload, omitted_items = trim_audit_payload(body.audit_payload)
    partial_note = (
        f"- IMPORTANT: {omitted_items} further item(s) were omitted to fit this request. "
        f"The data below is INCOMPLETE: never state or imply that no alerts were triggered, "
        f"and say the summary covers only part of the findings.\n"
        if omitted_items
        else ""
    )
    prompt = f"""
You are a clinical pharmacology assistant for ARPA.
Summarize ONLY the provided audit JSON for category "{body.category}".
Strict safety rules:
- Ground every statement strictly in audit_payload; never invent drug interactions, lab values, doses, or claims not in the JSON.
- Only state that no alerts were triggered when every list in the JSON is empty AND no items were omitted.
- ARPA stores known risks only. An empty list, or overall_risk "NO_RULE_MATCHED", means no rule matched. Never call the combination safe, low-risk or interaction-free.
{partial_note}- Keep `why`, `suggested_step`, and `monitoring_plan` concise (1 crisp sentence each, ~120 chars max) for a clinician.
- Preserve `evidence_source` accurately based on the provided data/guidelines.

Audit JSON:
{compact_payload}
"""

    try:
        # An explicit timeout: without one a slow Gemini call holds a worker
        # open indefinitely, and the whole service stops answering.
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=int(config.GEMINI_BRIEF_TIMEOUT_S * 1000)
            ),
        )
        model_name = config.GEMINI_MODEL
        resp = client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=ClinicalBriefSchema,
                temperature=0.1,
            ),
        )
        parsed = json.loads(resp.text or "{}")
        if isinstance(parsed, list):
            parsed = parsed[0] if (parsed and isinstance(parsed[0], dict)) else {}
        if not isinstance(parsed, dict):
            parsed = {}

        return {
            "omitted_items": omitted_items,
            "partial": omitted_items > 0,
            "severity": str(parsed.get("severity") or "Review").strip(),
            "why": str(parsed.get("why") or "").strip(),
            "suggested_step": str(parsed.get("suggested_step") or "").strip(),
            "monitoring_plan": str(parsed.get("monitoring_plan") or "").strip(),
            "evidence_source": str(
                parsed.get("evidence_source")
                or "ARPA_Pro PostgreSQL + Grounded AI Brief"
            ).strip(),
        }
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"AI clinical brief error: {type(exc).__name__}: {exc}",
        )


# ARPA Scribe: stylus prescription pad (Android tablet demo)
from scribe_api import router as scribe_router  # noqa: E402

app.include_router(scribe_router)

# Apollo brand -> ingredients -> WHO ATC code, with the doctor's selection (/apollo)
from apollo_api import router as apollo_router  # noqa: E402

app.include_router(apollo_router)
