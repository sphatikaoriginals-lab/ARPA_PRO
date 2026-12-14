import argparse
import csv
import os
import re
from collections import defaultdict
from pathlib import Path
from dotenv import load_dotenv
import psycopg

load_dotenv()

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DIR = PROJECT_DIR / "data_sources" / "nrces_cdci"
DEFAULT_DB_URL = os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")
BATCH_SIZE = 2000

NULL_TOKENS = {
    "", "na", "n/a", "nil", "none", "null", "-", "--",
    "unknown", "not applicable", "not available",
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


def clean_text(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = re.sub(r"[ \t]+", " ", raw).strip()
    if cleaned.lower() in NULL_TOKENS:
        return None
    return cleaned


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


def add_unique_text(bucket: list[str], value: str | None) -> None:
    if not value:
        return
    norm = re.sub(r"\s+", " ", value.lower()).strip()
    for idx, existing in enumerate(bucket):
        ex_norm = re.sub(r"\s+", " ", existing.lower()).strip()
        if norm == ex_norm or norm in ex_norm:
            return
        if ex_norm in norm:
            bucket[idx] = value
            return
    bucket.append(value)


def join_texts(bucket: list[str], sep: str = "\n") -> str | None:
    return sep.join(bucket) if bucket else None


def chunked_executemany(cur: psycopg.Cursor, label: str, sql: str, rows: list[tuple]) -> None:
    total = len(rows)
    if total == 0:
        print(f"  {label:32s}: 0 rows")
        return
    for i in range(0, total, BATCH_SIZE):
        cur.executemany(sql, rows[i : i + BATCH_SIZE])
    print(f"  {label:32s}: {total:,} rows upserted")


def import_nrces_clinical(folder: Path = DEFAULT_DIR) -> None:
    sub_file = folder / "SubstanceMaster.txt"
    gen_file = folder / "GenericMaster.txt"
    brand_file = folder / "BrandMaster.txt"

    for req in (sub_file, gen_file, brand_file):
        if not req.exists():
            raise FileNotFoundError(f"Missing required NRCeS file: {req}")

    print("Reading NRCeS CDCI TSV files...")
    sub_rows = read_tsv(sub_file)
    gen_rows = read_tsv(gen_file)
    brand_rows = read_tsv(brand_file)

    with psycopg.connect(DEFAULT_DB_URL) as conn:
        with conn.cursor() as cur:
            # Load existing ingredient lookup maps (SNOMED_IN first, name fallback)
            cur.execute("SELECT LOWER(generic_name::text), ingredient_id FROM ingredients")
            existing_ing_by_name = dict(cur.fetchall())

            cur.execute(
                """
                SELECT identifier_value::text, entity_id
                FROM drug_identifiers
                WHERE entity_type = 'ingredient' AND identifier_type = 'SNOMED_IN'
                """
            )
            snomed_to_ing = dict(cur.fetchall())

            # Load existing product lookup maps for Brand -> Generic linking
            cur.execute("SELECT LOWER(brand_name::text), product_id FROM drug_products")
            existing_prd_by_name = dict(cur.fetchall())

            cur.execute(
                """
                SELECT identifier_value::text, entity_id
                FROM drug_identifiers
                WHERE entity_type = 'product' AND identifier_type = 'SNOMED_IN'
                """
            )
            snomed_to_prd = dict(cur.fetchall())

            # Accumulator per ingredient_id
            ing_acc: dict[str, dict] = defaultdict(
                lambda: {
                    "snomed_ids": [],
                    "substance_description": [],
                    "toxicity": [],
                    "therapeutic_role": [],
                    "indication": [],
                    "contraindication": [],
                    "drug_interactions": [],
                    "drug_classification": [],
                    "regulatory_source": [],
                    "smiles": None,
                    "inchi": None,
                    "iupac_name": None,
                    "last_updated_on": "",
                }
            )

            # 1. Process SubstanceMaster.txt (Toxicity, Substance Description, SMILES, InChI, IUPAC)
            sub_id_to_ing_id: dict[str, str] = {}
            sub_with_clinical = 0

            for r in sub_rows:
                sub_code = r.get("Identifier", "")
                sub_name = r.get("Substance Name", "")
                if not sub_code:
                    continue

                ing_id = snomed_to_ing.get(sub_code)
                if not ing_id and sub_name:
                    ing_id = resolve_ingredient_id(sub_name, existing_ing_by_name)
                if not ing_id:
                    continue

                sub_id_to_ing_id[sub_code] = ing_id

                desc = clean_text(r.get("Substance Description"))
                tox = clean_text(r.get("Toxicity"))
                smiles = clean_text(r.get("SMILE"))
                inchi = clean_text(r.get("InChI"))
                iupac = clean_text(r.get("IUPAC Name"))
                updated = clean_text(r.get("last_updated_on")) or ""

                if not any((desc, tox, smiles, inchi, iupac)):
                    continue

                sub_with_clinical += 1
                rec = ing_acc[ing_id]
                if sub_code not in rec["snomed_ids"]:
                    rec["snomed_ids"].append(sub_code)
                add_unique_text(rec["substance_description"], desc)
                add_unique_text(rec["toxicity"], tox)
                if smiles and not rec["smiles"]:
                    rec["smiles"] = smiles
                if inchi and not rec["inchi"]:
                    rec["inchi"] = inchi
                if iupac and not rec["iupac_name"]:
                    rec["iupac_name"] = iupac
                if updated > rec["last_updated_on"]:
                    rec["last_updated_on"] = updated

            # 2. Process GenericMaster.txt (Indication, Contra Indication, Interaction with Drugs, etc.)
            generic_batch: list[tuple] = []
            valid_generic_ids: set[str] = set()
            gen_with_clinical = 0

            for r in gen_rows:
                gen_id = r.get("Identifier", "")
                gen_name = r.get("Generic Name", "")
                if not gen_id or not gen_name:
                    continue

                role = clean_text(r.get("Therapeutic Role"))
                indication = clean_text(r.get("Indication"))
                contra = clean_text(r.get("Contra Indication"))
                interactions = clean_text(r.get("Interaction with Drugs"))
                classification = clean_text(r.get("Classification of Drugs"))
                reg_source = clean_text(r.get("Source/ Regulatory"))
                updated = clean_text(r.get("last_updated_on")) or ""

                if not any((role, indication, contra, interactions, classification, reg_source)):
                    continue

                gen_with_clinical += 1
                sub_codes = [s.strip() for s in r.get("Substance Identifier", "").split("+") if s.strip()]
                mapped_ings = []
                for sc in sub_codes:
                    iid = sub_id_to_ing_id.get(sc) or snomed_to_ing.get(sc)
                    if iid and iid not in mapped_ings:
                        mapped_ings.append(iid)

                is_combo = len(sub_codes) > 1 or len(mapped_ings) > 1
                valid_generic_ids.add(gen_id)

                generic_batch.append(
                    (
                        gen_id,
                        gen_name,
                        mapped_ings,
                        is_combo,
                        role,
                        indication,
                        contra,
                        interactions,
                        classification,
                        reg_source,
                        "NRCeS_CDCI",
                        updated or None,
                    )
                )

                # Roll single-ingredient clinical text up onto ingredient_clinical_metadata
                if not is_combo and len(mapped_ings) == 1:
                    rec = ing_acc[mapped_ings[0]]
                    add_unique_text(rec["therapeutic_role"], role)
                    add_unique_text(rec["indication"], indication)
                    add_unique_text(rec["contraindication"], contra)
                    add_unique_text(rec["drug_interactions"], interactions)
                    add_unique_text(rec["drug_classification"], classification)
                    add_unique_text(rec["regulatory_source"], reg_source)
                    if updated > rec["last_updated_on"]:
                        rec["last_updated_on"] = updated

            # 3. Prepare ingredient_clinical_metadata rows
            ing_batch: list[tuple] = []
            for ing_id, rec in ing_acc.items():
                ing_batch.append(
                    (
                        ing_id,
                        rec["snomed_ids"][0] if rec["snomed_ids"] else None,
                        join_texts(rec["substance_description"]),
                        join_texts(rec["toxicity"]),
                        join_texts(rec["therapeutic_role"], sep="; "),
                        join_texts(rec["indication"]),
                        join_texts(rec["contraindication"]),
                        join_texts(rec["drug_interactions"]),
                        join_texts(rec["drug_classification"], sep="; "),
                        join_texts(rec["regulatory_source"], sep="; "),
                        rec["smiles"],
                        rec["inchi"],
                        rec["iupac_name"],
                        "NRCeS_CDCI",
                        rec["last_updated_on"] or None,
                    )
                )

            # 4. Link existing drug_products to their NRCeS Generic Identifier (only for generics with clinical profiles)
            brand_gen_links: set[tuple] = set()
            for r in brand_rows:
                gen_id = r.get("Generic Identifier", "")
                if gen_id not in valid_generic_ids:
                    continue
                bcode = r.get("Identifier", "")
                bname = r.get("Brand Name", "")
                pid = snomed_to_prd.get(bcode) or existing_prd_by_name.get(bname.lower())
                if pid:
                    brand_gen_links.add(("product", pid, "NRCES_GENERIC_ID", gen_id, "NRCeS_CDCI"))

            print(
                f"Detected clinical records -> SubstanceMaster: {sub_with_clinical:,} | "
                f"GenericMaster: {gen_with_clinical:,} | Brand-Generic links: {len(brand_gen_links):,}"
            )
            print("Writing batches to PostgreSQL...")

            chunked_executemany(
                cur,
                "ingredient_clinical_metadata",
                """
                INSERT INTO ingredient_clinical_metadata (
                    ingredient_id, snomed_substance_id, substance_description, toxicity,
                    therapeutic_role, indication, contraindication, drug_interactions,
                    drug_classification, regulatory_source, smiles, inchi, iupac_name,
                    source, last_updated_on, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                ON CONFLICT (ingredient_id, source) DO UPDATE SET
                    snomed_substance_id   = COALESCE(EXCLUDED.snomed_substance_id, ingredient_clinical_metadata.snomed_substance_id),
                    substance_description = COALESCE(EXCLUDED.substance_description, ingredient_clinical_metadata.substance_description),
                    toxicity              = COALESCE(EXCLUDED.toxicity, ingredient_clinical_metadata.toxicity),
                    therapeutic_role      = COALESCE(EXCLUDED.therapeutic_role, ingredient_clinical_metadata.therapeutic_role),
                    indication            = COALESCE(EXCLUDED.indication, ingredient_clinical_metadata.indication),
                    contraindication      = COALESCE(EXCLUDED.contraindication, ingredient_clinical_metadata.contraindication),
                    drug_interactions     = COALESCE(EXCLUDED.drug_interactions, ingredient_clinical_metadata.drug_interactions),
                    drug_classification   = COALESCE(EXCLUDED.drug_classification, ingredient_clinical_metadata.drug_classification),
                    regulatory_source     = COALESCE(EXCLUDED.regulatory_source, ingredient_clinical_metadata.regulatory_source),
                    smiles                = COALESCE(EXCLUDED.smiles, ingredient_clinical_metadata.smiles),
                    inchi                 = COALESCE(EXCLUDED.inchi, ingredient_clinical_metadata.inchi),
                    iupac_name            = COALESCE(EXCLUDED.iupac_name, ingredient_clinical_metadata.iupac_name),
                    last_updated_on       = COALESCE(EXCLUDED.last_updated_on, ingredient_clinical_metadata.last_updated_on),
                    updated_at            = NOW()
                """,
                ing_batch,
            )

            chunked_executemany(
                cur,
                "generic_clinical_profiles",
                """
                INSERT INTO generic_clinical_profiles (
                    nrces_generic_id, generic_name, ingredient_ids, is_combination,
                    therapeutic_role, indication, contraindication, drug_interactions,
                    drug_classification, regulatory_source, source, last_updated_on, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                ON CONFLICT (nrces_generic_id) DO UPDATE SET
                    generic_name        = EXCLUDED.generic_name,
                    ingredient_ids      = EXCLUDED.ingredient_ids,
                    is_combination      = EXCLUDED.is_combination,
                    therapeutic_role    = EXCLUDED.therapeutic_role,
                    indication          = EXCLUDED.indication,
                    contraindication    = EXCLUDED.contraindication,
                    drug_interactions   = EXCLUDED.drug_interactions,
                    drug_classification = EXCLUDED.drug_classification,
                    regulatory_source   = EXCLUDED.regulatory_source,
                    last_updated_on     = EXCLUDED.last_updated_on,
                    updated_at          = NOW()
                """,
                generic_batch,
            )

            chunked_executemany(
                cur,
                "drug_identifiers (NRCES_GENERIC_ID)",
                """
                INSERT INTO drug_identifiers
                    (entity_type, entity_id, identifier_type, identifier_value, source)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (entity_type, entity_id, identifier_type, identifier_value) DO NOTHING
                """,
                list(brand_gen_links),
            )

    print("\nNRCeS Clinical Metadata Import Complete.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Import Indication, Contra Indication, Interaction with Drugs, and Toxicity from NRCeS CDCI TSV files."
    )
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR, help="Path to unzipped NRCeS CDCI folder")
    args = parser.parse_args()
    import_nrces_clinical(folder=args.dir)