import os
import re
import psycopg

DEFAULT_DB_URL = os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")

# Skip multi-drug combinations and generic WHO bucket labels
EXCLUDE_PATTERN = re.compile(
    r"(?:\bcombinations?\b|\bvarious\b|\bother\b|\bpreparations\b|\band\b|,)",
    re.IGNORECASE,
)


def seed_ingredients() -> None:
    with psycopg.connect(DEFAULT_DB_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    MIN(atc_name::text) AS substance_name,
                    ARRAY_AGG(atc_code ORDER BY atc_code) AS codes
                FROM who_atc_codes
                WHERE atc_level = 5
                GROUP BY atc_name
                ORDER BY atc_name
                """
            )
            substances = cur.fetchall()

            cur.execute("SELECT generic_name::text, ingredient_id FROM ingredients")
            existing = {name.lower(): ing_id for name, ing_id in cur.fetchall()}

            cur.execute(
                """
                SELECT COALESCE(MAX(CAST(SUBSTRING(ingredient_id FROM 4) AS INTEGER)), 0)
                FROM ingredients
                WHERE ingredient_id ~ '^ING[0-9]+$'
                """
            )
            next_num = cur.fetchone()[0] + 1

            new_ingredients = []
            identifier_rows = []
            skipped_buckets = 0

            for raw_name, codes in substances:
                clean_name = raw_name.strip()
                if not clean_name or EXCLUDE_PATTERN.search(clean_name):
                    skipped_buckets += 1
                    continue

                key = clean_name.lower()
                if key in existing:
                    ing_id = existing[key]
                else:
                    ing_id = f"ING{next_num:04d}"
                    next_num += 1
                    display_name = clean_name.capitalize()
                    single_atc = codes[0] if len(codes) == 1 else None
                    new_ingredients.append((ing_id, display_name, display_name, single_atc))
                    existing[key] = ing_id

                for code in codes:
                    identifier_rows.append(("ingredient", ing_id, "ATC", code, "WHO_ATC"))

            if new_ingredients:
                cur.executemany(
                    """
                    INSERT INTO ingredients (ingredient_id, generic_name, preferred_name, atc_code)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (ingredient_id) DO NOTHING
                    """,
                    new_ingredients,
                )

            if identifier_rows:
                cur.executemany(
                    """
                    INSERT INTO drug_identifiers
                        (entity_type, entity_id, identifier_type, identifier_value, source)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (entity_type, entity_id, identifier_type, identifier_value) DO NOTHING
                    """,
                    identifier_rows,
                )

    print(f"New ingredients created     : {len(new_ingredients):,}")
    print(f"ATC identifiers linked      : {len(identifier_rows):,}")
    print(f"Non-single buckets skipped  : {skipped_buckets:,}")


if __name__ == "__main__":
    seed_ingredients()