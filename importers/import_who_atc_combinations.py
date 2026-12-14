import csv
import os
from pathlib import Path
import psycopg

PROJECT_DIR = Path(__file__).resolve().parent.parent
CSV_PATH = PROJECT_DIR / "data_sources" / "who_atc" / "who_atc_ddd_combinations.csv"
DEFAULT_DB_URL = os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")
NULL_TOKENS = {"", "na", "n/a", "null", "none"}


def clean(val: str | None) -> str | None:
    s = (val or "").strip()
    return None if s.lower() in NULL_TOKENS else s


def import_combinations() -> None:
    if not CSV_PATH.exists():
        raise FileNotFoundError(f"Combinations CSV not found at {CSV_PATH}")

    with psycopg.connect(DEFAULT_DB_URL) as conn:
        with conn.cursor() as cur:
            # Ensure the table and indexes exist
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS who_atc_ddd_combinations (
                    combo_ddd_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    atc_code TEXT NOT NULL REFERENCES who_atc_codes(atc_code) ON DELETE CASCADE,
                    brand_name TEXT,
                    dosage_form TEXT,
                    ingredients TEXT NOT NULL,
                    ddd_comb TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_who_combo_unique
                ON who_atc_ddd_combinations (
                    atc_code,
                    COALESCE(brand_name, ''),
                    COALESCE(dosage_form, ''),
                    ingredients,
                    ddd_comb
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_who_combo_atc_code
                ON who_atc_ddd_combinations(atc_code)
                """
            )

            cur.execute("SELECT atc_code FROM who_atc_codes")
            valid_codes = {row[0] for row in cur.fetchall()}

            rows = []
            skipped = 0
            with open(CSV_PATH, mode="r", encoding="utf-8-sig", newline="") as fh:
                for row in csv.DictReader(fh):
                    code = (clean(row.get("atc_code")) or "").upper()
                    ingredients = clean(row.get("ingredients"))
                    ddd_comb = clean(row.get("ddd_comb"))

                    if not code or code not in valid_codes or not ingredients or not ddd_comb:
                        skipped += 1
                        continue

                    rows.append((
                        code,
                        clean(row.get("brand_name")),
                        clean(row.get("dosage_form")),
                        ingredients,
                        ddd_comb,
                    ))

            cur.executemany(
                """
                INSERT INTO who_atc_ddd_combinations
                    (atc_code, brand_name, dosage_form, ingredients, ddd_comb)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                """,
                rows,
            )

    print(f"Combination DDD rows loaded : {len(rows):,}")
    print(f"Skipped rows                : {skipped}")


if __name__ == "__main__":
    import_combinations()