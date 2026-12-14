import json
import os
import re
import sys
import time
from decimal import Decimal, InvalidOperation
from dotenv import load_dotenv
import psycopg
import requests

load_dotenv()

DEFAULT_DB_URL = os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")
EKA_BASE_URL = os.getenv("EKA_BASE_URL", "https://api.eka.care").rstrip("/")
EKA_CLIENT_ID = os.getenv("EKA_CLIENT_ID", "").strip()
EKA_CLIENT_SECRET = os.getenv("EKA_CLIENT_SECRET", "").strip()
EKA_BEARER_TOKEN = os.getenv("EKA_BEARER_TOKEN", "").strip()

STRENGTH_RE = re.compile(
    r"(?P<val>\d+(?:\.\d+)?)\s*(?P<unit>mg|mcg|ug|g|gm|ml|iu|%|units?|mmol|meq)\b"
    r"(?:\s*/\s*(?P<denom>\d+(?:\.\d+)?\s*(?:ml|g|mg|tablet|capsule|puff|spray|drop|vial)))?",
    re.IGNORECASE,
)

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
    " sodium",
    " potassium",
    " hydrochloride",
    " hcl",
    " maleate",
    " tartrate",
    " mesylate",
    " besylate",
    " besilate",
    " calcium",
    " magnesium",
    " sulfate",
    " sulphate",
    " phosphate",
    " acetate",
    " succinate",
    " fumarate",
    " citrate",
    " dihydrate",
    " trihydrate",
    " monohydrate",
    " anhydrous",
    " ip",
    " bp",
    " usp",
)


def _is_set(val: str) -> bool:
    return bool(val) and not val.startswith(("your_", "paste_your_"))


class EkaCareClient:
    def __init__(self) -> None:
        self.access_token: str | None = EKA_BEARER_TOKEN if _is_set(EKA_BEARER_TOKEN) else None
        self.expires_at: float = float("inf") if self.access_token else 0.0

    def is_configured(self) -> bool:
        return bool(self.access_token) or (_is_set(EKA_CLIENT_ID) and _is_set(EKA_CLIENT_SECRET))

    def authenticate(self) -> str:
        if self.access_token and time.time() < self.expires_at - 60:
            return self.access_token

        url = f"{EKA_BASE_URL}/connect-auth/v1/account/login"
        resp = requests.post(
            url,
            json={"client_id": EKA_CLIENT_ID, "client_secret": EKA_CLIENT_SECRET},
            headers={"Content-Type": "application/json"},
            timeout=15,
        )
        if not resp.ok:
            raise RuntimeError(f"Eka Auth failed ({resp.status_code}) at {url}: {resp.text}")

        data = resp.json()
        self.access_token = data["access_token"]
        self.expires_at = time.time() + int(data.get("expires_in", 1800))
        return self.access_token

    def search_drugs(self, query: str, limit: int = 20) -> list[dict]:
        if not self.is_configured():
            raise RuntimeError("Eka Care credentials are not configured in .env")

        token = self.authenticate()
        url = f"{EKA_BASE_URL}/medical-db/v1/drugs-and-labs"
        resp = requests.get(
            url,
            params={"q": query, "limit": limit, "s_type": "drug"},
            headers={"Authorization": f"Bearer {token}"},
            timeout=15,
        )
        if not resp.ok:
            raise RuntimeError(f"Eka Drug Search failed ({resp.status_code}) at {url}: {resp.text}")

        payload = resp.json()
        if isinstance(payload, list):
            return payload
        for key in ("drugs", "data", "results", "medications", "items"):
            if isinstance(payload.get(key), list):
                return payload[key]
        return []


def _next_id(cur: psycopg.Cursor, table: str, col: str, prefix: str) -> int:
    cur.execute(
        f"""
        SELECT COALESCE(MAX(CAST(SUBSTRING({col} FROM {len(prefix) + 1}) AS INTEGER)), 0)
        FROM {table}
        WHERE {col} ~ '^{prefix}[0-9]+$'
        """
    )
    return cur.fetchone()[0] + 1


def _resolve_ingredient_key(name: str, existing_ing: dict[str, str]) -> str | None:
    """Match an Eka generic name against existing WHO ATC ingredients."""
    k = re.sub(r"\s+", " ", name.strip().lower())
    if k in existing_ing:
        return existing_ing[k]

    aliased = SPELLING_ALIASES.get(k)
    if aliased and aliased in existing_ing:
        return existing_ing[aliased]

    # Try stripping common pharmaceutical salt suffixes to match base INN
    base = k
    changed = True
    while changed:
        changed = False
        for suf in SALT_SUFFIXES:
            if base.endswith(suf):
                base = base[: -len(suf)].strip()
                changed = True
    if base in existing_ing:
        return existing_ing[base]
    aliased_base = SPELLING_ALIASES.get(base)
    if aliased_base and aliased_base in existing_ing:
        return existing_ing[aliased_base]

    return None


def _parse_generic_name(raw_generic: str) -> list[tuple[str, Decimal | None, str | None, str | None]]:
    """
    Parse Eka generic_name strings such as:
      'Pantoprazole (40mg)'
      'Pantoprazole (40mg) + Domperidone (30mg)'
      'Paracetamol (250mg/5ml)'
    Returns list of (ingredient_name, strength_value, strength_unit, basis_override).
    """
    results: list[tuple[str, Decimal | None, str | None, str | None]] = []
    if not raw_generic:
        return results

    for part in re.split(r"\s*\+\s*", raw_generic.strip()):
        part = part.strip()
        if not part:
            continue

        val, unit, basis_override = None, None, None
        match = STRENGTH_RE.search(part)
        if match:
            try:
                dec = Decimal(match.group("val"))
                if dec > 0:
                    val = dec
                    unit = match.group("unit").lower()
                    if match.group("denom"):
                        basis_override = f"per {match.group('denom').strip().lower()}"
            except InvalidOperation:
                pass

        # Remove parenthesized strength blocks and loose strength tokens from the name
        clean_name = re.sub(r"\([^)]*\)", "", part)
        clean_name = STRENGTH_RE.sub("", clean_name)
        clean_name = re.sub(r"\s+", " ", clean_name).strip(" -:,+/")

        if clean_name:
            results.append((clean_name, val, unit, basis_override))

    return results


def sync_eka_search_to_db(
    query: str,
    limit: int = 25,
    client: EkaCareClient | None = None,
    verbose: bool = True,
) -> tuple[int, int]:
    """Fetch Indian branded drugs from Eka Care API and upsert into PostgreSQL."""
    client = client or EkaCareClient()
    if not client.is_configured():
        return (0, 0)

    items = client.search_drugs(query, limit=limit)
    if not items:
        return (0, 0)

    saved_products = 0
    linked_compositions = 0

    with psycopg.connect(DEFAULT_DB_URL) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT LOWER(brand_name::text), product_id FROM drug_products")
            existing_prd = dict(cur.fetchall())

            cur.execute("SELECT LOWER(generic_name::text), ingredient_id FROM ingredients")
            existing_ing = dict(cur.fetchall())

            next_prd = _next_id(cur, "drug_products", "product_id", "PRD")
            next_frm = _next_id(cur, "drug_formulations", "formulation_id", "FRM")
            next_ing = _next_id(cur, "ingredients", "ingredient_id", "ING")

            for item in items:
                # Skip synthetic search echoes and non-drug items (e.g. cosmetics without generic_name)
                if item.get("include_suggestion") is True:
                    continue

                eka_id = str(item.get("id") or "").strip()
                brand_name = (item.get("name") or "").strip()
                raw_generic = (item.get("generic_name") or "").strip()

                if not eka_id or not brand_name or not raw_generic:
                    continue

                manufacturer = (item.get("manufacturer_name") or "").strip() or None
                product_type = (item.get("product_type") or "").strip() or None
                pack_size = (item.get("product_sku") or "").strip() or None
                common_name = (item.get("common_name") or "").strip()
                dosage_obj = item.get("dosage") if isinstance(item.get("dosage"), dict) else {}
                dosage_form = (dosage_obj.get("dosage_form") or product_type or "").strip() or None
                unit_name = (dosage_obj.get("unit") or dosage_form or "unit").strip().lower()

                bkey = brand_name.lower()
                if bkey in existing_prd:
                    product_id = existing_prd[bkey]
                    cur.execute(
                        """
                        UPDATE drug_products
                        SET manufacturer = COALESCE(manufacturer, %s),
                            product_type = COALESCE(product_type, %s),
                            dosage_form  = COALESCE(dosage_form, %s),
                            pack_size    = COALESCE(pack_size, %s)
                        WHERE product_id = %s
                        """,
                        (manufacturer, product_type, dosage_form, pack_size, product_id),
                    )
                else:
                    product_id = f"PRD{next_prd:05d}"
                    next_prd += 1
                    cur.execute(
                        """
                        INSERT INTO drug_products (
                            product_id, brand_name, manufacturer, product_type,
                            dosage_form, pack_size, market_status
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 'Active')
                        """,
                        (product_id, brand_name, manufacturer, product_type, dosage_form, pack_size),
                    )
                    existing_prd[bkey] = product_id
                    saved_products += 1

                    if dosage_form:
                        frm_id = f"FRM{next_frm:05d}"
                        next_frm += 1
                        cur.execute(
                            """
                            INSERT INTO drug_formulations (formulation_id, product_id, dosage_form)
                            VALUES (%s, %s, %s)
                            """,
                            (frm_id, product_id, dosage_form),
                        )

                cur.execute(
                    """
                    INSERT INTO drug_identifiers
                        (entity_type, entity_id, identifier_type, identifier_value, source)
                    VALUES ('product', %s, 'EKA_ID', %s, 'EkaCare')
                    ON CONFLICT DO NOTHING
                    """,
                    (product_id, eka_id),
                )

                if common_name and common_name.lower() != bkey:
                    cur.execute(
                        """
                        INSERT INTO drug_synonyms (entity_type, entity_id, synonym, synonym_type)
                        VALUES ('product', %s, %s, 'brand_alias')
                        ON CONFLICT DO NOTHING
                        """,
                        (product_id, common_name),
                    )

                default_basis = f"per {unit_name}"
                for gname, val, unit, basis_override in _parse_generic_name(raw_generic):
                    ing_id = _resolve_ingredient_key(gname, existing_ing)
                    if not ing_id:
                        ing_id = f"ING{next_ing:04d}"
                        next_ing += 1
                        display = gname.capitalize()
                        cur.execute(
                            """
                            INSERT INTO ingredients (ingredient_id, generic_name, preferred_name)
                            VALUES (%s, %s, %s)
                            """,
                            (ing_id, display, display),
                        )
                        existing_ing[gname.lower()] = ing_id

                    if val is not None and unit:
                        cur.execute(
                            """
                            INSERT INTO product_ingredients (
                                product_id, ingredient_id, strength_value, strength_unit, basis, is_active
                            )
                            VALUES (%s, %s, %s, %s, %s, TRUE)
                            ON CONFLICT DO NOTHING
                            """,
                            (product_id, ing_id, val, unit, basis_override or default_basis),
                        )
                        linked_compositions += cur.rowcount

    if verbose:
        print(f"Eka Care synced '{query}': +{saved_products} brand(s), +{linked_compositions} composition link(s)")
    return (saved_products, linked_compositions)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--raw":
        q = " ".join(sys.argv[2:]) or "Pan 40"
        print(json.dumps(EkaCareClient().search_drugs(q, limit=3), indent=2))
    else:
        q = " ".join(sys.argv[1:]) or "Pantoprazole"
        sync_eka_search_to_db(q, limit=25)