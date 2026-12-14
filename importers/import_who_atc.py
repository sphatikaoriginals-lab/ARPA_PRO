import csv
import logging
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
import psycopg

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CSV = PROJECT_DIR / "data_sources" / "who_atc" / "who_atc_ddd.csv"
LOG_PATH = PROJECT_DIR / "logs" / "who_atc_import.log"
DEFAULT_DB_URL = os.getenv("ARPA_DATABASE_URL", "dbname=arpa_pro")

# Map ATC code string length -> (level, parent_code_length)
LEVEL_MAP = {
    1: (1, None),
    3: (2, 1),
    4: (3, 3),
    5: (4, 4),
    7: (5, 5),
}

NULL_TOKENS = {"", "na", "n/a", "null", "none"}


def setup_logger() -> logging.Logger:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("who_atc_importer")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = logging.FileHandler(LOG_PATH, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    return logger


def clean_val(raw: str | None) -> str:
    val = (raw or "").strip()
    return "" if val.lower() in NULL_TOKENS else val


def pick_col(row: dict[str, str], *candidates: str) -> str:
    lower_map = {k.strip().lower(): clean_val(v) for k, v in row.items() if k}
    for name in candidates:
        if lower_map.get(name):
            return lower_map[name]
    return ""


def parse_decimal(value: str) -> Decimal | None:
    if not value:
        return None
    try:
        dec = Decimal(value.replace(",", "."))
        return dec if dec > 0 else None
    except InvalidOperation:
        return None


def import_who_atc(csv_path: Path = DEFAULT_CSV, conninfo: str = DEFAULT_DB_URL) -> None:
    logger = setup_logger()
    if not csv_path.exists():
        raise FileNotFoundError(f"WHO ATC CSV not found at {csv_path}")

    atc_rows: dict[str, tuple[str, str, int, str | None]] = {}
    ddd_rows: list[tuple[str, Decimal, str, str, str | None]] = []
    skipped_rows = 0
    bad_ddd_rows = 0

    with open(csv_path, mode="r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for line_num, row in enumerate(reader, start=2):
            code = pick_col(row, "atc_code", "code", "atc").upper()
            name = pick_col(row, "atc_name", "name", "substance", "description")

            if len(code) not in LEVEL_MAP or not name:
                skipped_rows += 1
                logger.warning("Line %d skipped: invalid code=%r or name=%r", line_num, code, name)
                continue

            level, parent_len = LEVEL_MAP[len(code)]
            parent_code = code[:parent_len] if parent_len else None
            atc_rows[code] = (code, name, level, parent_code)

            raw_ddd = pick_col(row, "ddd", "ddd_value")
            ddd_unit = pick_col(row, "uom", "unit", "ddd_unit")
            adm_route = pick_col(row, "adm_r", "route", "adm_route")
            note = pick_col(row, "note", "notes", "comment") or None

            if raw_ddd:
                ddd_val = parse_decimal(raw_ddd)
                if ddd_val is not None and ddd_unit and adm_route:
                    ddd_rows.append((code, ddd_val, ddd_unit, adm_route, note))
                else:
                    bad_ddd_rows += 1
                    logger.warning(
                        "Line %d unparsed DDD for %s: ddd=%r unit=%r route=%r",
                        line_num, code, raw_ddd, ddd_unit, adm_route,
                    )

    ordered_atc = sorted(atc_rows.values(), key=lambda r: (r[2], r[0]))

    with psycopg.connect(conninfo) as conn:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO who_atc_codes (atc_code, atc_name, atc_level, parent_code)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (atc_code) DO UPDATE SET
                    atc_name = EXCLUDED.atc_name,
                    atc_level = EXCLUDED.atc_level,
                    parent_code = EXCLUDED.parent_code,
                    updated_at = CURRENT_TIMESTAMP
                """,
                ordered_atc,
            )

            if ddd_rows:
                cur.executemany(
                    """
                    INSERT INTO who_atc_ddd (atc_code, ddd_value, ddd_unit, adm_route, note)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (atc_code, ddd_value, ddd_unit, adm_route, note) DO NOTHING
                    """,
                    ddd_rows,
                )

            # Sync unambiguous 1-to-1 Level 5 ATC codes to any existing ingredients
            cur.execute(
                """
                UPDATE ingredients i
                SET atc_code = a.atc_code
                FROM (
                    SELECT atc_name, MIN(atc_code) AS atc_code
                    FROM who_atc_codes
                    WHERE atc_level = 5
                    GROUP BY atc_name
                    HAVING COUNT(*) = 1
                ) a
                WHERE i.atc_code IS NULL
                  AND (i.preferred_name = a.atc_name OR i.generic_name = a.atc_name)
                """
            )
            linked_ingredients = cur.rowcount

            # Sync all Level 5 ATC codes into drug_identifiers
            cur.execute(
                """
                INSERT INTO drug_identifiers (entity_type, entity_id, identifier_type, identifier_value, source)
                SELECT 'ingredient', i.ingredient_id, 'ATC', a.atc_code, 'WHO_ATC'
                FROM ingredients i
                JOIN who_atc_codes a
                  ON a.atc_level = 5
                 AND (i.preferred_name = a.atc_name OR i.generic_name = a.atc_name)
                ON CONFLICT (entity_type, entity_id, identifier_type, identifier_value) DO NOTHING
                """
            )
            added_identifiers = cur.rowcount

    summary = (
        f"WHO ATC import complete | codes={len(ordered_atc):,} | "
        f"ddds={len(ddd_rows):,} | skipped={skipped_rows} | bad_ddd={bad_ddd_rows} | "
        f"linked_ingredients={linked_ingredients} | added_identifiers={added_identifiers}"
    )
    logger.info(summary)
    print(f"WHO ATC codes loaded   : {len(ordered_atc):,}")
    print(f"WHO DDD rows loaded    : {len(ddd_rows):,}")
    print(f"Skipped rows           : {skipped_rows}")
    print(f"Unparsed DDD rows      : {bad_ddd_rows}")
    print(f"Ingredients linked     : {linked_ingredients}")
    print(f"ATC identifiers added  : {added_identifiers}")
    print(f"Log written to         : {LOG_PATH}")


if __name__ == "__main__":
    csv_arg = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_CSV
    import_who_atc(csv_arg)