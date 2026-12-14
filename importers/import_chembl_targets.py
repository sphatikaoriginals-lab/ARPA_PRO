import argparse
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from dotenv import load_dotenv
import psycopg

load_dotenv()

DEFAULT_DB_URL = os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")
CHEMBL_API_BASE = "https://www.ebi.ac.uk/chembl/api/data"
REF_CODE = "CHEMBL_37"

CHEMBL_REFERENCE = (
    REF_CODE,
    "ChEMBL Database Release 37 — Curated Drug Mechanisms and Human Protein Targets",
    "EMBL-EBI (European Bioinformatics Institute)",
    2026,
    "MOLECULAR_TARGETS",
    (
        "EMBL-EBI ChEMBL Database Release 37 (2026), licensed CC BY-SA 3.0. "
        "Zdrazil B, Felix E, Hunter F, et al. The ChEMBL Database in 2023. "
        "Nucleic Acids Res. 2024;52(D1):D1180-D1192."
    ),
    "https://www.ebi.ac.uk/chembl/",
)

SALT_SUFFIXES = (
    "hydrochloride", "dihydrochloride", "trihydrochloride", "hcl",
    "sodium", "disodium", "potassium", "calcium", "magnesium",
    "maleate", "fumarate", "tartrate", "succinate", "mesylate", "mesilate",
    "besylate", "besilate", "tosylate", "sulfate", "sulphate", "phosphate",
    "acetate", "citrate", "nitrate", "bromide", "chloride", "iodide",
    "gluconate", "lactate", "propionate", "valerate", "butyrate", "benzoate",
    "monohydrate", "dihydrate", "trihydrate", "hydrate", "anhydrous",
    "tromethamine", "trometamol", "meglumine", "pamoate", "oxalate", "stearate",
    "etexilate", "medoxomil", "axetil", "proxetil", "pivoxil", "disoproxil",
)
SALT_RE = re.compile(
    r"\b(" + "|".join(sorted(SALT_SUFFIXES, key=len, reverse=True)) + r")\b",
    flags=re.IGNORECASE,
)


def norm_name(text: str | None) -> str:
    if not text:
        return ""
    s = text.strip().lower()
    s = re.sub(r"[^a-z0-9\s\-]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def strip_salt(text: str | None) -> str:
    base = SALT_RE.sub(" ", norm_name(text))
    return re.sub(r"\s+", " ", base).strip()


def _build_ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


SSL_CONTEXT = _build_ssl_context()


def fetch_json(url: str, retries: int = 4, timeout: int = 45) -> dict[str, Any]:
    headers = {
        "Accept": "application/json",
        "User-Agent": "ARPA_Pro-Clinical-CDS/2.0 (ChEMBL-37-Importer)",
    }
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_err = exc
            wait = min(2.0 ** attempt, 12.0)
            print(f"  [retry {attempt}/{retries}] {exc} — sleeping {wait:.0f}s...")
            time.sleep(wait)
    raise RuntimeError(f"Failed to fetch {url}: {last_err}")


def fetch_all_mechanisms(page_limit: int = 1000) -> list[dict[str, Any]]:
    """Download all curated drug mechanisms from ChEMBL (~7 paginated GET calls)."""
    results: list[dict[str, Any]] = []
    offset = 0
    total = None
    while True:
        url = f"{CHEMBL_API_BASE}/mechanism.json?limit={page_limit}&offset={offset}"
        data = fetch_json(url)
        batch = data.get("mechanisms") or []
        results.extend(batch)
        meta = data.get("page_meta") or {}
        total = meta.get("total_count", total)
        print(f"  Fetched mechanisms: {len(results):,}" + (f" / {total:,}" if total else ""))
        if not meta.get("next") or not batch:
            break
        offset += page_limit
    return results


def fetch_by_chembl_ids(
    resource: str,
    list_key: str,
    id_field: str,
    ids: list[str],
    only_fields: str | None = None,
    batch_size: int = 80,
) -> dict[str, dict[str, Any]]:
    """Batch-fetch ChEMBL molecules or targets by ID list."""
    out: dict[str, dict[str, Any]] = {}
    unique_ids = sorted(set(i for i in ids if i))
    total_batches = (len(unique_ids) + batch_size - 1) // batch_size

    for idx in range(0, len(unique_ids), batch_size):
        chunk = unique_ids[idx : idx + batch_size]
        params: dict[str, str] = {
            f"{id_field}__in": ",".join(chunk),
            "limit": "1000",
        }
        if only_fields:
            params["only"] = only_fields
        url = f"{CHEMBL_API_BASE}/{resource}.json?{urllib.parse.urlencode(params)}"
        data = fetch_json(url)
        for item in data.get(list_key) or []:
            cid = item.get(id_field)
            if cid:
                out[cid] = item

        bnum = (idx // batch_size) + 1
        if bnum == 1 or bnum % 10 == 0 or bnum == total_batches:
            print(f"  Batch-fetched {resource}: {bnum}/{total_batches} ({len(out):,} records)")
    return out


def classify_target(pref_name: str, ec_number: str | None, comp_descs: list[str]) -> str:
    blob = " ".join([pref_name or "", *comp_descs]).lower()

    if any(
        k in blob
        for k in (
            "nuclear receptor", "peroxisome proliferator", "glucocorticoid receptor",
            "mineralocorticoid receptor", "estrogen receptor", "androgen receptor",
            "progesterone receptor", "thyroid hormone receptor", "retinoic acid receptor",
            "vitamin d3 receptor", "pregnane x receptor", "farnesoid x",
        )
    ):
        return "NUCLEAR_RECEPTOR"

    if any(
        k in blob
        for k in (
            "ion channel", "calcium channel", "sodium channel", "potassium channel",
            "chloride channel", "gaba-a", "nicotinic acetylcholine", "nmda",
            "glutamate receptor ionotropic", "ryanodine", "voltage-gated",
            "ligand-gated", "5-ht3", "trpv", "hcn channel", "herg",
        )
    ):
        return "ION_CHANNEL"

    if any(
        k in blob
        for k in (
            "transporter", "cotransporter", "co-transporter", "exchanger",
            "symporter", "antiporter", "solute carrier", "p-glycoprotein",
            "multidrug resistance", "atp-binding cassette", "sodium/potassium-transporting",
            "potassium-transporting atpase", "proton pump", "uptake",
        )
    ):
        return "TRANSPORTER"

    if any(
        k in blob
        for k in (
            "receptor", "adrenoceptor", "gpcr", "muscarinic", "adrenergic",
            "histamine h", "serotonin", "dopamine d", "opioid", "angiotensin",
            "purinergic", "p2y", "integrin", "toll-like", "chemokine",
        )
    ):
        return "RECEPTOR"

    if ec_number or any(
        k in blob
        for k in (
            "kinase", "cyclooxygenase", "synthase", "synthetase", "reductase",
            "dehydrogenase", "oxidase", "transferase", "hydrolase", "protease",
            "peptidase", "esterase", "phosphatase", "cyclase", "isomerase",
            "ligase", "anhydrase", "topoisomerase", "polymerase", "cytochrome",
            "dipeptidyl", "convert", "beta-lactamase", "transpeptidase", "ase",
        )
    ):
        return "ENZYME"

    return "STRUCTURAL_OR_OTHER"


def load_arpa_ingredient_indexes(cur: psycopg.Cursor) -> tuple[dict[str, str], dict[str, list[str]], dict[str, set[str]]]:
    cur.execute("SELECT ingredient_id, generic_name::text, atc_code FROM ingredients")
    exact_map: dict[str, str] = {}
    base_map: dict[str, list[str]] = {}
    atc_map: dict[str, set[str]] = {}

    for ing_id, generic_name, atc_code in cur.fetchall():
        n = norm_name(generic_name)
        if n and n not in exact_map:
            exact_map[n] = ing_id
        b = strip_salt(generic_name)
        if len(b) >= 4:
            base_map.setdefault(b, [])
            if ing_id not in base_map[b]:
                base_map[b].append(ing_id)
        if atc_code and len(atc_code.strip()) == 7:
            atc_map.setdefault(atc_code.strip().upper(), set()).add(ing_id)

    cur.execute(
        """
        SELECT entity_id, UPPER(TRIM(identifier_value::text))
        FROM drug_identifiers
        WHERE entity_type = 'ingredient'
          AND identifier_type = 'ATC'
          AND LENGTH(TRIM(identifier_value::text)) = 7
        """
    )
    for ing_id, atc7 in cur.fetchall():
        atc_map.setdefault(atc7, set()).add(ing_id)

    return exact_map, base_map, atc_map


def match_molecule_to_arpa(
    mol: dict[str, Any],
    exact_map: dict[str, str],
    base_map: dict[str, list[str]],
    atc_map: dict[str, set[str]],
) -> tuple[str | None, str | None]:
    # 1. Exact preferred name match
    pref = norm_name(mol.get("pref_name"))
    if pref and pref in exact_map:
        return exact_map[pref], "EXACT_NAME"

    # 2. Exact ChEMBL synonym match (e.g., Aspirin <-> Acetylsalicylic acid, Acetaminophen <-> Paracetamol)
    synonyms = mol.get("molecule_synonyms") or []
    for syn_obj in synonyms:
        sname = norm_name(syn_obj.get("molecule_synonym"))
        if sname and sname in exact_map:
            return exact_map[sname], "SYNONYM"

    # 3. Unambiguous 7-character WHO ATC code match
    for code in mol.get("atc_classifications") or []:
        c = str(code).strip().upper()
        if len(c) == 7 and c in atc_map and len(atc_map[c]) == 1:
            return next(iter(atc_map[c])), "ATC"

    # 4. Salt-stripped base name fallback (only if unambiguous in arpa_pro)
    b_pref = strip_salt(mol.get("pref_name"))
    if b_pref and b_pref in base_map and len(base_map[b_pref]) == 1:
        return base_map[b_pref][0], "BASE_SALT"

    for syn_obj in synonyms:
        b_syn = strip_salt(syn_obj.get("molecule_synonym"))
        if b_syn and b_syn in base_map and len(base_map[b_syn]) == 1:
            return base_map[b_syn][0], "BASE_SALT"

    return None, None


def to_bool(val: Any) -> bool | None:
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    return str(val).strip() in ("1", "true", "True", "t")


def main() -> None:
    parser = argparse.ArgumentParser(description="Import ChEMBL 37 human protein targets, receptors, enzymes & Reactome xrefs into arpa_pro.")
    parser.add_argument("--human-only", action="store_true", help="Import only Homo sapiens targets (excludes bacterial/viral targets).")
    parser.add_argument("--batch-size", type=int, default=80, help="ChEMBL API batch size for molecule/target lookups.")
    args = parser.parse_args()

    print("Step 1/5: Loading existing arpa_pro ingredient lookup indexes...")
    with psycopg.connect(DEFAULT_DB_URL) as conn:
        with conn.cursor() as cur:
            exact_map, base_map, atc_map = load_arpa_ingredient_indexes(cur)
    print(f"  Loaded {len(exact_map):,} ingredients | {len(atc_map):,} 7-char WHO ATC keys")

    print("Step 2/5: Fetching curated drug mechanisms from ChEMBL 37 API...")
    mechanisms = fetch_all_mechanisms(page_limit=1000)

    mol_ids: list[str] = []
    for m in mechanisms:
        if m.get("molecule_chembl_id"):
            mol_ids.append(m["molecule_chembl_id"])
        if m.get("parent_molecule_chembl_id"):
            mol_ids.append(m["parent_molecule_chembl_id"])

    print(f"Step 3/5: Batch-fetching {len(set(mol_ids)):,} unique ChEMBL drug molecules...")
    molecules_by_id = fetch_by_chembl_ids(
        resource="molecule",
        list_key="molecules",
        id_field="molecule_chembl_id",
        ids=mol_ids,
        only_fields="molecule_chembl_id,pref_name,molecule_synonyms,atc_classifications,max_phase",
        batch_size=args.batch_size,
    )

    # Match ChEMBL mechanisms to arpa_pro ingredients
    matched_mechs: list[tuple[str, str, str, dict[str, Any], float | None]] = []
    matched_ing_chembl: dict[str, str] = {}
    needed_target_ids: set[str] = set()

    for m in mechanisms:
        t_id = m.get("target_chembl_id")
        if not t_id:
            continue
        mol_id = m.get("molecule_chembl_id")
        parent_id = m.get("parent_molecule_chembl_id")

        ing_id = None
        match_method = None
        used_mol_id = None
        max_phase = None

        for candidate_id in (parent_id, mol_id):
            if not candidate_id or candidate_id not in molecules_by_id:
                continue
            mol_obj = molecules_by_id[candidate_id]
            ing_id, match_method = match_molecule_to_arpa(mol_obj, exact_map, base_map, atc_map)
            if ing_id:
                used_mol_id = candidate_id
                mp = mol_obj.get("max_phase")
                max_phase = float(mp) if mp is not None else None
                break

        if ing_id and match_method and used_mol_id:
            matched_mechs.append((ing_id, match_method, used_mol_id, m, max_phase))
            matched_ing_chembl.setdefault(ing_id, used_mol_id)
            needed_target_ids.add(t_id)

    print(
        f"  Matched {len(matched_ing_chembl):,} arpa_pro ingredients across "
        f"{len(matched_mechs):,} mechanism records and {len(needed_target_ids):,} unique targets"
    )

    print(f"Step 4/5: Batch-fetching {len(needed_target_ids):,} ChEMBL biological targets (UniProt + Gene + Reactome xrefs)...")
    targets_by_id = fetch_by_chembl_ids(
        resource="target",
        list_key="targets",
        id_field="target_chembl_id",
        ids=list(needed_target_ids),
        only_fields=None,
        batch_size=args.batch_size,
    )

    target_rows: list[tuple] = []
    component_rows: dict[tuple[str, str], tuple] = {}
    pathway_rows: dict[str, tuple] = {}
    target_pathway_rows: dict[tuple[str, str], tuple] = {}
    valid_target_ids: set[str] = set()

    for t_id, t in targets_by_id.items():
        organism = (t.get("organism") or "Unknown").strip()
        is_human = organism.lower() == "homo sapiens"
        if args.human_only and not is_human:
            continue

        pref_name = (t.get("pref_name") or t_id).strip()
        target_type = (t.get("target_type") or "UNKNOWN").strip()
        tax_id = int(t["tax_id"]) if t.get("tax_id") is not None else None

        comps = t.get("target_components") or []
        comp_descs: list[str] = []
        primary_uniprot = None
        primary_gene = None
        primary_ec = None

        for comp in comps:
            acc = (comp.get("accession") or "").strip()
            cdesc = (comp.get("component_description") or "").strip()
            ctype = (comp.get("component_type") or "").strip() or None
            rel = (comp.get("relationship") or "").strip() or None
            if cdesc:
                comp_descs.append(cdesc)

            gene_sym = None
            ec_num = None
            for syn in comp.get("target_component_synonyms") or []:
                stype = (syn.get("syn_type") or "").upper()
                sval = (syn.get("component_synonym") or "").strip()
                if stype == "GENE_SYMBOL" and sval and not gene_sym:
                    gene_sym = sval
                elif stype == "EC_NUMBER" and sval and not ec_num:
                    ec_num = sval

            if acc:
                if not primary_uniprot:
                    primary_uniprot = acc
                if gene_sym and not primary_gene:
                    primary_gene = gene_sym
                if ec_num and not primary_ec:
                    primary_ec = ec_num

                component_rows[(t_id, acc)] = (
                    t_id,
                    acc,
                    gene_sym,
                    cdesc or None,
                    ctype,
                    rel,
                    ec_num,
                )

            # Capture embedded Reactome human pathway cross-references
            for xref in comp.get("target_component_xrefs") or []:
                if (xref.get("xref_src_db") or "").strip().lower() == "reactome":
                    pid = (xref.get("xref_id") or "").strip()
                    pname = (xref.get("xref_name") or pid).strip()
                    if pid:
                        pathway_rows[pid] = (
                            pid,
                            pname,
                            None,
                            None,
                            organism if is_human else organism,
                            "Reactome_via_ChEMBL",
                            f"https://reactome.org/content/detail/{pid}",
                        )
                        target_pathway_rows[(t_id, pid)] = (
                            t_id,
                            pid,
                            acc or None,
                            "Reactome_via_ChEMBL",
                        )

        t_class = classify_target(pref_name, primary_ec, comp_descs)
        valid_target_ids.add(t_id)
        target_rows.append(
            (
                t_id,
                t_id,
                pref_name,
                target_type,
                t_class,
                organism,
                is_human,
                tax_id,
                primary_uniprot,
                primary_gene,
                primary_ec,
                REF_CODE,
            )
        )

    action_rows: dict[tuple[str, str, str], tuple] = {}
    for ing_id, match_method, used_mol_id, m, max_phase in matched_mechs:
        t_id = m.get("target_chembl_id")
        if not t_id or t_id not in valid_target_ids:
            continue
        action_type = (m.get("action_type") or "MODULATOR").strip().upper()
        moa = (m.get("mechanism_of_action") or f"{action_type.title()} of {t_id}").strip()
        key = (ing_id, t_id, action_type)
        action_rows[key] = (
            ing_id,
            t_id,
            used_mol_id,
            action_type,
            moa,
            to_bool(m.get("direct_interaction")),
            to_bool(m.get("molecular_mechanism")),
            to_bool(m.get("disease_efficacy")),
            max_phase,
            (m.get("selectivity_comment") or "").strip() or None,
            (m.get("site_id") and str(m.get("site_id"))) or None,
            match_method,
            REF_CODE,
            REF_CODE,
        )

    print("Step 5/5: Writing targets, UniProt components, actions, and Reactome xrefs to PostgreSQL...")
    with psycopg.connect(DEFAULT_DB_URL) as conn:
        with conn.cursor() as cur:
            # 1. Seed ChEMBL 37 citation in scientific_references
            cur.execute(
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
                CHEMBL_REFERENCE,
            )

            # 2. Upsert biological_targets
            cur.executemany(
                """
                INSERT INTO biological_targets (
                    target_id, chembl_target_id, pref_name, target_type, target_class,
                    organism, is_human, tax_id, primary_uniprot_id, primary_gene_symbol,
                    ec_number, source
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (target_id) DO UPDATE SET
                    pref_name           = EXCLUDED.pref_name,
                    target_type         = EXCLUDED.target_type,
                    target_class        = EXCLUDED.target_class,
                    organism            = EXCLUDED.organism,
                    is_human            = EXCLUDED.is_human,
                    tax_id              = EXCLUDED.tax_id,
                    primary_uniprot_id  = EXCLUDED.primary_uniprot_id,
                    primary_gene_symbol = EXCLUDED.primary_gene_symbol,
                    ec_number           = EXCLUDED.ec_number,
                    source              = EXCLUDED.source,
                    updated_at          = NOW()
                """,
                target_rows,
            )

            # 3. Upsert target_protein_components
            cur.executemany(
                """
                INSERT INTO target_protein_components (
                    target_id, uniprot_accession, gene_symbol, protein_name,
                    component_type, relationship, ec_number
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (target_id, uniprot_accession) DO UPDATE SET
                    gene_symbol    = COALESCE(EXCLUDED.gene_symbol, target_protein_components.gene_symbol),
                    protein_name   = COALESCE(EXCLUDED.protein_name, target_protein_components.protein_name),
                    component_type = COALESCE(EXCLUDED.component_type, target_protein_components.component_type),
                    relationship   = COALESCE(EXCLUDED.relationship, target_protein_components.relationship),
                    ec_number      = COALESCE(EXCLUDED.ec_number, target_protein_components.ec_number)
                """,
                list(component_rows.values()),
            )

            # 4. Upsert ingredient_target_actions
            cur.executemany(
                """
                INSERT INTO ingredient_target_actions (
                    ingredient_id, target_id, molecule_chembl_id, action_type,
                    mechanism_of_action, direct_interaction, molecular_mechanism,
                    disease_efficacy, max_phase, selectivity_comment,
                    binding_site_name, match_method, evidence_source, ref_code
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (ingredient_id, target_id, action_type) DO UPDATE SET
                    molecule_chembl_id  = EXCLUDED.molecule_chembl_id,
                    mechanism_of_action = EXCLUDED.mechanism_of_action,
                    direct_interaction  = EXCLUDED.direct_interaction,
                    molecular_mechanism = EXCLUDED.molecular_mechanism,
                    disease_efficacy    = EXCLUDED.disease_efficacy,
                    max_phase           = EXCLUDED.max_phase,
                    selectivity_comment = EXCLUDED.selectivity_comment,
                    match_method        = EXCLUDED.match_method,
                    evidence_source     = EXCLUDED.evidence_source,
                    ref_code            = EXCLUDED.ref_code,
                    updated_at          = NOW()
                """,
                list(action_rows.values()),
            )

            # 5. Upsert biological_pathways & target_pathways
            if pathway_rows:
                cur.executemany(
                    """
                    INSERT INTO biological_pathways (
                        pathway_id, pathway_name, superpathway, organ_system,
                        organism, source, url
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (pathway_id) DO UPDATE SET
                        pathway_name = EXCLUDED.pathway_name,
                        url          = COALESCE(EXCLUDED.url, biological_pathways.url),
                        updated_at   = NOW()
                    """,
                    list(pathway_rows.values()),
                )

            if target_pathway_rows:
                cur.executemany(
                    """
                    INSERT INTO target_pathways (target_id, pathway_id, uniprot_accession, source)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (target_id, pathway_id) DO NOTHING
                    """,
                    list(target_pathway_rows.values()),
                )

            # 6. Store CHEMBL_ID in drug_identifiers safely (no constraint assumptions)
            chembl_id_rows = [(ing_id, cid) for ing_id, cid in matched_ing_chembl.items()]
            cur.executemany(
                """
                INSERT INTO drug_identifiers (entity_type, entity_id, identifier_type, identifier_value)
                SELECT 'ingredient', %s, 'CHEMBL_ID', %s
                WHERE NOT EXISTS (
                    SELECT 1 FROM drug_identifiers
                    WHERE entity_type = 'ingredient'
                      AND entity_id = %s
                      AND identifier_type = 'CHEMBL_ID'
                      AND identifier_value::text = %s
                )
                """,
                [(ing_id, cid, ing_id, cid) for ing_id, cid in chembl_id_rows],
            )

    print("\nChEMBL 37 Molecular Target Import Complete:")
    print(f"  biological_targets        : {len(target_rows):,}")
    print(f"  target_protein_components : {len(component_rows):,} (UniProt subunits)")
    print(f"  ingredient_target_actions : {len(action_rows):,} (matched ingredients: {len(matched_ing_chembl):,})")
    print(f"  biological_pathways       : {len(pathway_rows):,} (Reactome xrefs)")
    print(f"  target_pathways           : {len(target_pathway_rows):,}")


if __name__ == "__main__":
    main()
