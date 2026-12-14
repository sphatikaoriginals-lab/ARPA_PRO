import argparse
import csv
import os
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from dotenv import load_dotenv
import psycopg

load_dotenv()

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DIR = PROJECT_DIR / "data_sources" / "nrces_cdci"
DEFAULT_DB_URL = os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")
BATCH_SIZE = 5000
MAX_NUMERIC = Decimal("99999999")

STRENGTH_RE = re.compile(
    r"(?P<val>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>%|(?:micrograms?|milligrams?|grams?|international\s+units?|million\s+units?|units?|mcg|ug|mg|gm|g|ml|l|iu|mmol|meq)\b)"
    r"(?:\s*/\s*(?P<denom>(?:\d+(?:\.\d+)?\s*)?(?:ml|l|g|mg|tablet|capsule|puff|spray|drop|vial|actuation|dose|patch|sachet|ampoule)\b))?",
    re.IGNORECASE,
)

UNIT_NORMALIZATION = {
    "microgram": "mcg",
    "micrograms": "mcg",
    "ug": "mcg",
    "milligram": "mg",
    "milligrams": "mg",
    "gram": "g",
    "grams": "g",
    "gm": "g",
    "international unit": "IU",
    "international units": "IU",
    "iu": "IU",
    "million unit": "MIU",
    "million units": "MIU",
    "unit": "unit",
    "units": "unit",
    "ml": "ml",
    "l": "L",
    "mmol": "mmol",
    "meq": "mEq",
    "%": "%",
}

SPELLING_ALIASES = {
    "amoxycillin": "amoxicillin",
    "acetaminophen": "paracetamol",
    "frusemide": "furosemide",
    "lignocaine": "lidocaine",
    "adrenaline": "epinephrine",
    "noradrenaline": "norepinephrine",
    "sulphamethoxazole": "sulfamethoxazole",
    "dicyclomine": "dicycloverine",
    "thyroxine": "levothyroxine sodium",
    "levothyroxine": "levothyroxine sodium",
    "chlorthalidone": "chlortalidone",
    "cephalexin": "cefalexin",
    "rifampin": "rifampicin",
    "phenobarbitone": "phenobarbital",
    "sodium valproate": "valproic acid",
}

SALT_SUFFIXES = (
    " dihydrochloride", " trihydrochloride", " hydrochloride", " hcl",
    " disodium", " dipotassium", " sodium", " potassium", " calcium", " magnesium",
    " maleate", " tartrate", " mesylate", " mesilate", " besylate", " besilate",
    " sulfate", " sulphate", " phosphate", " acetate", " succinate", " fumarate",
    " citrate", " benzoate", " propionate", " dipropionate", " valerate", " furoate",
    " bromide", " chloride", " nitrate", " oxide", " hydroxide", " carbonate",
    " bicarbonate", " gluconate", " lactate", " stearate", " palmitate", " estolate",
    " axetil", " proxetil", " pivoxil", " medoxomil", " trometamol", " olamine",
    " meglumine", " sesquihydrate", " monohydrate", " dihydrate", " trihydrate",
    " hemihydrate", " hydrate", " anhydrous", " ip", " bp", " usp",
)


def read_tsv(path: Path) -> list[dict[str, str]]:
    with open(path, mode="r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        return [
            {k.strip(): (v or "").strip() for k, v in row.items() if k is not None}
            for row in reader
        ]


def strip_salts(name: str) -> str:
    base = re.sub(r"\s+", " ", name.strip().lower())
    changed = True
    while changed:
        changed = False
        for suf in SALT_SUFFIXES:
            if base.endswith(suf):
                base = base[: -len(suf)].strip()
                changed = True
    return base


def resolve_ingredient_id(name: str, existing_ing: dict[str, str]) -> str | None:
    k = re.sub(r"\s+", " ", name.strip().lower())
    if k in existing_ing:
        return existing_ing[k]
    if k in SPELLING_ALIASES and SPELLING_ALIASES[k] in existing_ing:
        return existing_ing[SPELLING_ALIASES[k]]

    base = strip_salts(k)
    if base in existing_ing:
        return existing_ing[base]
    if base in SPELLING_ALIASES and SPELLING_ALIASES[base] in existing_ing:
        return existing_ing[SPELLING_ALIASES[base]]
    return None


def parse_mol_weight(raw: str) -> Decimal | None:
    if not raw:
        return None
    m = re.search(r"\d+(?:\.\d+)?", raw)
    if not m:
        return None
    try:
        val = Decimal(m.group(0))
        return val if 0 < val <= MAX_NUMERIC else None
    except InvalidOperation:
        return None


def normalize_unit(raw_unit: str) -> str:
    key = re.sub(r"\s+", " ", raw_unit.strip().lower())
    return UNIT_NORMALIZATION.get(key, key)


def extract_strength_for_substance(
    generic_name: str,
    sub_name: str,
    all_matches: list[re.Match],
    idx: int,
    total_subs: int,
) -> re.Match | None:
    """Match strength immediately following the substance name in Generic Name, with positional fallback."""
    if generic_name and sub_name:
        g_low = generic_name.lower()
        candidates = [sub_name.lower(), strip_salts(sub_name)]
        for cand in candidates:
            if not cand or len(cand) < 3:
                continue
            pos = g_low.find(cand)
            if pos != -1:
                after = generic_name[pos + len(cand) :]
                # Stop before the next ingredient separator (' and ' or ' + ')
                clause = re.split(r"\s+(?:and|\+)\s+", after, maxsplit=1, flags=re.IGNORECASE)[0]
                m = STRENGTH_RE.search(clause)
                if m:
                    return m

    if idx < len(all_matches):
        return all_matches[idx]
    if total_subs == 1 and all_matches:
        return all_matches[0]
    return None


def infer_formulation_meta(brand_name: str, dosage_form: str | None) -> tuple[str | None, str | None]:
    text = f"{brand_name} {dosage_form or ''}".lower()

    release_type = None
    for kw, label in (
        ("gastro-resistant", "Delayed release"),
        ("enteric", "Delayed release"),
        ("delayed-release", "Delayed release"),
        ("delayed release", "Delayed release"),
        ("prolonged-release", "Prolonged release"),
        ("prolonged release", "Prolonged release"),
        ("extended-release", "Extended release"),
        ("extended release", "Extended release"),
        ("sustained-release", "Sustained release"),
        ("sustained release", "Sustained release"),
        ("modified-release", "Modified release"),
        ("modified release", "Modified release"),
    ):
        if kw in text:
            release_type = label
            break

    coating = None
    for kw, label in (
        ("film-coated", "Film coated"),
        ("film coated", "Film coated"),
        ("enteric-coated", "Enteric coated"),
        ("enteric coated", "Enteric coated"),
        ("sugar-coated", "Sugar coated"),
        ("sugar coated", "Sugar coated"),
    ):
        if kw in text:
            coating = label
            break

    return release_type, coating


def get_next_num(cur: psycopg.Cursor, table: str, id_col: str, prefix: str) -> int:
    cur.execute(
        f"""
        SELECT COALESCE(MAX(CAST(SUBSTRING({id_col} FROM {len(prefix) + 1}) AS INTEGER)), 0)
        FROM {table}
        WHERE {id_col} ~ '^{prefix}[0-9]+$'
        """
    )
    return cur.fetchone()[0] + 1


def chunked_executemany(cur: psycopg.Cursor, label: str, sql: str, rows: list[tuple]) -> None:
    total = len(rows)
    if total == 0:
        print(f"  {label:28s}: 0 rows")
        return
    for i in range(0, total, BATCH_SIZE):
        cur.executemany(sql, rows[i : i + BATCH_SIZE])
    print(f"  {label:28s}: {total:,} rows processed")


def import_nrces_cdci(folder: Path = DEFAULT_DIR, limit: int | None = None) -> None:
    required = [
        "SubstanceMaster.txt",
        "GenericMaster.txt",
        "BrandMaster.txt",
        "ProductMaster.txt",
        "SupplierMaster.txt",
        "DrugFormMaster.txt",
        "RouteOfAdministrationMaster.txt",
    ]
    missing = [f for f in required if not (folder / f).exists()]
    if missing:
        raise FileNotFoundError(f"Missing NRCeS files in {folder}: {missing}")

    print("Loading NRCeS CDCI TSV files into memory...")
    suppliers = {
        r["Identifier"]: r["Supplier Name"]
        for r in read_tsv(folder / "SupplierMaster.txt")
        if r.get("Identifier") and r.get("Supplier Name")
    }
    forms = {
        r["Id"]: r["Dose Form"]
        for r in read_tsv(folder / "DrugFormMaster.txt")
        if r.get("Id") and r.get("Dose Form")
    }
    routes = {
        r["Identifier"]: r["RouteOfAdministration"]
        for r in read_tsv(folder / "RouteOfAdministrationMaster.txt")
        if r.get("Identifier") and r.get("RouteOfAdministration")
    }
    products_alias = {
        r["Identifier"]: r["Product Name"]
        for r in read_tsv(folder / "ProductMaster.txt")
        if r.get("Identifier") and r.get("Product Name")
    }
    substance_rows = read_tsv(folder / "SubstanceMaster.txt")
    generic_rows = read_tsv(folder / "GenericMaster.txt")
    brand_rows = read_tsv(folder / "BrandMaster.txt")

    if limit:
        brand_rows = brand_rows[:limit]

    substances_by_id = {
        r["Identifier"]: r["Substance Name"]
        for r in substance_rows
        if r.get("Identifier") and r.get("Substance Name")
    }

    generics_by_id = {}
    for r in generic_rows:
        gid = r.get("Identifier", "")
        if not gid:
            continue
        sub_ids = [s.strip() for s in r.get("Substance Identifier", "").split("+") if s.strip()]
        route_ids = [x.strip() for x in r.get("Route of Administration", "").split("+") if x.strip()]
        form_ids = [x.strip() for x in r.get("Dose Form", "").split("+") if x.strip()]

        route_names = [routes[rid] for rid in route_ids if rid in routes]
        form_names = [forms[fid] for fid in form_ids if fid in forms]

        generics_by_id[gid] = {
            "generic_name": r.get("Generic Name", ""),
            "sub_ids": sub_ids,
            "dose_form": form_names[0] if form_names else None,
            "route": ", ".join(route_names) if route_names else None,
        }

    print(
        f"Parsed: {len(substance_rows):,} substances | {len(generics_by_id):,} generics | "
        f"{len(brand_rows):,} brands | {len(products_alias):,} product aliases | {len(suppliers):,} suppliers"
    )

    with psycopg.connect(DEFAULT_DB_URL) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT LOWER(generic_name::text), ingredient_id FROM ingredients")
            existing_ing = dict(cur.fetchall())

            cur.execute("SELECT LOWER(brand_name::text), product_id FROM drug_products")
            existing_prd = dict(cur.fetchall())

            next_ing = get_next_num(cur, "ingredients", "ingredient_id", "ING")
            next_prd = get_next_num(cur, "drug_products", "product_id", "PRD")
            next_frm = get_next_num(cur, "drug_formulations", "formulation_id", "FRM")

            # 1. Process SubstanceMaster -> ingredients + CAS/UNII/SNOMED_IN identifiers + chemical backfill
            new_ing_batch: list[tuple] = []
            chem_update_batch: list[tuple] = []
            id_set: set[tuple] = set()
            sub_id_to_ing_id: dict[str, str] = {}
            matched_who_subs = 0

            for r in substance_rows:
                sub_code = r.get("Identifier", "")
                sub_name = r.get("Substance Name", "")
                if not sub_code or not sub_name:
                    continue

                mol_formula = r.get("Molecular Formula") or None
                mol_weight = parse_mol_weight(r.get("Molecular Weight", ""))
                cas_num = r.get("CAS Number") or None
                unii = r.get("UNII") or None

                ing_id = resolve_ingredient_id(sub_name, existing_ing)
                if ing_id:
                    matched_who_subs += 1
                    if mol_formula or mol_weight is not None:
                        chem_update_batch.append((mol_formula, mol_weight, ing_id))
                else:
                    ing_id = f"ING{next_ing:05d}"
                    next_ing += 1
                    display = sub_name.strip()
                    new_ing_batch.append((ing_id, display, display, mol_formula, mol_weight))
                    existing_ing[display.lower()] = ing_id

                sub_id_to_ing_id[sub_code] = ing_id
                id_set.add(("ingredient", ing_id, "SNOMED_IN", sub_code, "NRCeS_CDCI"))
                if cas_num:
                    id_set.add(("ingredient", ing_id, "CAS", cas_num, "NRCeS_CDCI"))
                if unii:
                    id_set.add(("ingredient", ing_id, "UNII", unii, "NRCeS_CDCI"))

            # 2. Process BrandMaster -> drug_products, drug_formulations, drug_synonyms, product_ingredients
            new_prd_batch: list[tuple] = []
            new_frm_batch: list[tuple] = []
            syn_set: set[tuple] = set()
            link_set: set[tuple] = set()

            for r in brand_rows:
                bcode = r.get("Identifier", "")
                bname = r.get("Brand Name", "")
                if not bname:
                    continue

                p_alias_id = r.get("Product Identifier", "")
                sup_id = r.get("Supplier Identifier", "")
                gen_id = r.get("Generic Identifier", "")
                lic_status = r.get("License Status", "")

                manufacturer = suppliers.get(sup_id)
                alias_name = products_alias.get(p_alias_id, "")
                ginfo = generics_by_id.get(gen_id, {})
                dosage_form = ginfo.get("dose_form")
                route = ginfo.get("route")
                market_status = lic_status.title() if lic_status and lic_status.upper() != "UNKNOWN" else "Active"

                bkey = bname.lower()
                if bkey in existing_prd:
                    product_id = existing_prd[bkey]
                else:
                    product_id = f"PRD{next_prd:06d}"
                    next_prd += 1
                    existing_prd[bkey] = product_id
                    new_prd_batch.append((product_id, bname, manufacturer, dosage_form, market_status))

                    if dosage_form:
                        frm_id = f"FRM{next_frm:06d}"
                        next_frm += 1
                        release_type, coating = infer_formulation_meta(bname, dosage_form)
                        new_frm_batch.append((frm_id, product_id, release_type, dosage_form, route, coating))

                if bcode:
                    id_set.add(("product", product_id, "SNOMED_IN", bcode, "NRCeS_CDCI"))

                if alias_name and alias_name.lower() != bkey:
                    syn_set.add(("product", product_id, alias_name, "nrces_product_name"))

                # Link active ingredients & strengths from GenericMaster
                sub_ids = ginfo.get("sub_ids", [])
                g_name = ginfo.get("generic_name", "")
                all_matches = list(STRENGTH_RE.finditer(g_name))
                if not all_matches:
                    all_matches = list(STRENGTH_RE.finditer(bname))

                default_basis = f"per {(dosage_form or 'unit').lower()}"

                for idx, sid in enumerate(sub_ids):
                    ing_id = sub_id_to_ing_id.get(sid)
                    if not ing_id:
                        continue
                    sub_name = substances_by_id.get(sid, "")
                    match = extract_strength_for_substance(g_name, sub_name, all_matches, idx, len(sub_ids))
                    if not match:
                        continue

                    try:
                        val = Decimal(match.group("val"))
                        if not (0 < val <= MAX_NUMERIC):
                            continue
                    except InvalidOperation:
                        continue

                    unit = normalize_unit(match.group("unit"))
                    denom = match.group("denom")
                    basis = f"per {re.sub(r'\\s+', ' ', denom.strip().lower())}" if denom else default_basis
                    link_set.add((product_id, ing_id, val, unit, basis))

            print(f"\nMapped {matched_who_subs:,} / {len(substance_rows):,} NRCeS substances onto existing WHO ATC master ingredients.")
            print("Writing batches to PostgreSQL...")

            chunked_executemany(
                cur,
                "ingredients (new)",
                """
                INSERT INTO ingredients (ingredient_id, generic_name, preferred_name, molecular_formula, molecular_weight)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (ingredient_id) DO NOTHING
                """,
                new_ing_batch,
            )
            chunked_executemany(
                cur,
                "ingredients (chem backfill)",
                """
                UPDATE ingredients
                SET molecular_formula = COALESCE(molecular_formula, %s),
                    molecular_weight  = COALESCE(molecular_weight, %s)
                WHERE ingredient_id = %s
                """,
                chem_update_batch,
            )
            chunked_executemany(
                cur,
                "drug_products",
                """
                INSERT INTO drug_products (product_id, brand_name, manufacturer, dosage_form, market_status)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (product_id) DO NOTHING
                """,
                new_prd_batch,
            )
            chunked_executemany(
                cur,
                "drug_formulations",
                """
                INSERT INTO drug_formulations (formulation_id, product_id, release_type, dosage_form, route, coating)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (formulation_id) DO NOTHING
                """,
                new_frm_batch,
            )
            chunked_executemany(
                cur,
                "drug_identifiers",
                """
                INSERT INTO drug_identifiers
                    (entity_type, entity_id, identifier_type, identifier_value, source)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (entity_type, entity_id, identifier_type, identifier_value) DO NOTHING
                """,
                list(id_set),
            )
            chunked_executemany(
                cur,
                "drug_synonyms",
                """
                INSERT INTO drug_synonyms (entity_type, entity_id, synonym, synonym_type)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (entity_type, entity_id, synonym) DO NOTHING
                """,
                list(syn_set),
            )
            chunked_executemany(
                cur,
                "product_ingredients",
                """
                INSERT INTO product_ingredients
                    (product_id, ingredient_id, strength_value, strength_unit, basis, is_active)
                VALUES (%s, %s, %s, %s, %s, TRUE)
                ON CONFLICT DO NOTHING
                """,
                list(link_set),
            )

    print("\nNRCeS CDCI Bulk Import Complete.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Bulk-import NRCeS Common Drug Codes for India TSV files into PostgreSQL")
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR, help="Path to unzipped NRCeS CDCI folder")
    parser.add_argument("--limit", type=int, default=None, help="Optional limit on BrandMaster rows for quick testing")
    args = parser.parse_args()
    import_nrces_cdci(folder=args.dir, limit=args.limit)