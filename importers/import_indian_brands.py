import csv
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
import psycopg

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CSV = PROJECT_DIR / "data_sources" / "raw" / "indian_brands.csv"
DEFAULT_DB_URL = os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")


def get_next_num(cur: psycopg.Cursor, table: str, id_col: str, prefix: str) -> int:
    cur.execute(
        f"""
        SELECT COALESCE(MAX(CAST(SUBSTRING({id_col} FROM {len(prefix) + 1}) AS INTEGER)), 0)
        FROM {table}
        WHERE {id_col} ~ '^{prefix}[0-9]+$'
        """
    )
    return cur.fetchone()[0] + 1


def parse_ingredients(raw: str) -> list[tuple[str, Decimal, str, str]]:
    """Parse 'Name:Strength:Unit:Basis; Name2:Strength2:Unit2:Basis2'."""
    items = []
    for part in (raw or "").split(";"):
        part = part.strip()
        if not part:
            continue
        pieces = [p.strip() for p in part.split(":")]
        if len(pieces) != 4:
            continue
        name, val_str, unit, basis = pieces
        try:
            val = Decimal(val_str)
            if val > 0 and name and unit and basis:
                items.append((name, val, unit, basis))
        except InvalidOperation:
            continue
    return items


def import_brands(csv_path: Path = DEFAULT_CSV, conninfo: str = DEFAULT_DB_URL) -> None:
    if not csv_path.exists():
        raise FileNotFoundError(f"CSV file not found at {csv_path}")

    products_added = 0
    links_added = 0
    synonyms_added = 0
    new_apis_added = 0

    with psycopg.connect(conninfo) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT LOWER(brand_name::text), product_id FROM drug_products")
            existing_products = dict(cur.fetchall())

            cur.execute("SELECT LOWER(generic_name::text), ingredient_id FROM ingredients")
            existing_ingredients = dict(cur.fetchall())

            next_prd = get_next_num(cur, "drug_products", "product_id", "PRD")
            next_frm = get_next_num(cur, "drug_formulations", "formulation_id", "FRM")
            next_ing = get_next_num(cur, "ingredients", "ingredient_id", "ING")

            with open(csv_path, mode="r", encoding="utf-8-sig", newline="") as fh:
                for row in csv.DictReader(fh):
                    brand_name = (row.get("brand_name") or "").strip()
                    if not brand_name:
                        continue

                    brand_key = brand_name.lower()
                    if brand_key in existing_products:
                        product_id = existing_products[brand_key]
                    else:
                        product_id = f"PRD{next_prd:04d}"
                        next_prd += 1
                        cur.execute(
                            """
                            INSERT INTO drug_products (
                                product_id, brand_name, manufacturer, product_type,
                                dosage_form, pack_size, prescription_status, market_status
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                product_id,
                                brand_name,
                                (row.get("manufacturer") or "").strip() or None,
                                (row.get("product_type") or "").strip() or None,
                                (row.get("dosage_form") or "").strip() or None,
                                (row.get("pack_size") or "").strip() or None,
                                (row.get("prescription_status") or "").strip() or None,
                                (row.get("market_status") or "").strip() or "Active",
                            ),
                        )
                        existing_products[brand_key] = product_id
                        products_added += 1

                        # Insert formulation record for the new product
                        dosage_form = (row.get("dosage_form") or row.get("product_type") or "Unknown").strip()
                        formulation_id = f"FRM{next_frm:04d}"
                        next_frm += 1
                        cur.execute(
                            """
                            INSERT INTO drug_formulations (
                                formulation_id, product_id, release_type, dosage_form, route, coating
                            )
                            VALUES (%s, %s, %s, %s, %s, %s)
                            """,
                            (
                                formulation_id,
                                product_id,
                                (row.get("release_type") or "").strip() or None,
                                dosage_form,
                                (row.get("route") or "").strip() or None,
                                (row.get("coating") or "").strip() or None,
                            ),
                        )

                    # Insert brand aliases into drug_synonyms
                    for alias in (row.get("aliases") or "").split(";"):
                        alias = alias.strip()
                        if alias and alias.lower() != brand_key:
                            cur.execute(
                                """
                                INSERT INTO drug_synonyms (entity_type, entity_id, synonym, synonym_type)
                                VALUES ('product', %s, %s, 'brand_alias')
                                ON CONFLICT (entity_type, entity_id, synonym) DO NOTHING
                                """,
                                (product_id, alias),
                            )
                            synonyms_added += cur.rowcount

                    # Link active ingredients
                    for ing_name, strength_val, unit, basis in parse_ingredients(row.get("ingredients", "")):
                        ing_key = ing_name.lower()
                        if ing_key in existing_ingredients:
                            ing_id = existing_ingredients[ing_key]
                        else:
                            ing_id = f"ING{next_ing:04d}"
                            next_ing += 1
                            display = ing_name.capitalize()
                            cur.execute(
                                """
                                INSERT INTO ingredients (ingredient_id, generic_name, preferred_name)
                                VALUES (%s, %s, %s)
                                """,
                                (ing_id, display, display),
                            )
                            existing_ingredients[ing_key] = ing_id
                            new_apis_added += 1

                        cur.execute(
                            """
                            INSERT INTO product_ingredients (
                                product_id, ingredient_id, strength_value, strength_unit, basis, is_active
                            )
                            VALUES (%s, %s, %s, %s, %s, TRUE)
                            ON CONFLICT DO NOTHING
                            """,
                            (product_id, ing_id, strength_val, unit, basis),
                        )
                        links_added += cur.rowcount

    print(f"Indian brand products added : {products_added}")
    print(f"Product-ingredient links    : {links_added}")
    print(f"Brand aliases added         : {synonyms_added}")
    print(f"New non-ATC APIs created    : {new_apis_added}")


if __name__ == "__main__":
    csv_arg = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_CSV
    import_brands(csv_arg)