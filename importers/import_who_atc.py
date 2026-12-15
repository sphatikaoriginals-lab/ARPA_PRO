import csv
import logging
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from salt_forms import base_moiety  # noqa: E402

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

# One vocabulary for routes. The CSV mixes short WHO codes (O, P, R) with free
# text ('oral aerosol', 's.c. implant') and spells inhalation four ways, so
# adm_route as published cannot be grouped on.
#
# The three Inhal.* forms are deliberately NOT merged: tobramycin's DDD differs
# between inhalation solution and inhalation powder, so collapsing them would
# make two genuinely different rows collide on the unique key.
ROUTE_CODES: dict[str, str] = {
    "o": "O", "p": "P", "r": "R", "n": "N", "v": "V", "sl": "SL", "td": "TD",
    "inhal": "INHAL",
    "inhal.solution": "INHAL_SOL",
    "inhal.powder": "INHAL_POW",
    "inhal.aerosol": "INHAL_AER",
    "oral aerosol": "ORAL_AER",
    "instill.solution": "INSTILL",
    "implant": "IMPLANT", "s.c. implant": "IMPLANT",
    "intravesical": "INTRAVESICAL",
    "urethral": "URETHRAL",
    "lamella": "OPHTH_LAM",
    "ointment": "OPHTH_OINT",
    "chewing gum": "CHEW",
}

# Mass units -> milligrams. Units of biological activity (U, MU, TU, LSU),
# volume (ml), amount (mmol) and counts (tablet) have NO mass equivalent and
# must stay NULL: inventing one would be a dosing error waiting to happen.
MASS_TO_MG: dict[str, Decimal] = {
    "g": Decimal("1000"), "mg": Decimal("1"), "mcg": Decimal("0.001"),
}
UNIT_CLASS: dict[str, str] = {
    "g": "mass", "mg": "mass", "mcg": "mass",
    "ml": "volume", "mmol": "amount", "tablet": "count",
    "u": "activity", "mu": "activity", "tu": "activity", "lsu": "activity",
}


def route_code(adm_route: str) -> str | None:
    if not adm_route:
        return None
    return ROUTE_CODES.get(adm_route.strip().lower())


def ddd_in_mg(value: Decimal | None, unit: str) -> Decimal | None:
    factor = MASS_TO_MG.get((unit or "").strip().lower())
    if value is None or factor is None:
        return None
    return value * factor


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
    ddd_rows: list[tuple] = []
    skipped_rows = 0
    bad_ddd_rows = 0
    incomplete_rows = 0
    unmapped_routes: set[str] = set()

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
                if ddd_val is None:
                    # Only a DDD we cannot read as a number is unusable.
                    bad_ddd_rows += 1
                    logger.warning(
                        "Line %d unparsed DDD for %s: ddd=%r unit=%r route=%r",
                        line_num, code, raw_ddd, ddd_unit, adm_route,
                    )
                else:
                    # A missing unit or route is NOT a reason to drop the row.
                    # WHO publishes nine such rows itself (S01EB01 pilocarpine
                    # "0.4 ml" with no route; S01EC03 dorzolamide, S01EC04
                    # brinzolamide likewise -- for S01 ophthalmologicals the
                    # route is implicit in the class). Rejecting them lost nine
                    # real DDDs, and the loss only showed up in a log file.
                    rcode = route_code(adm_route)
                    if adm_route and rcode is None:
                        unmapped_routes.add(adm_route)
                        logger.warning(
                            "Line %d route %r for %s is not in ROUTE_CODES; "
                            "stored as published, route_code left NULL",
                            line_num, adm_route, code,
                        )
                    if not ddd_unit:
                        incomplete_rows += 1
                        logger.info("Line %d %s: DDD %s has no unit in the source",
                                    line_num, code, raw_ddd)
                    if not adm_route:
                        incomplete_rows += 1
                        logger.info("Line %d %s: DDD %s %s has no route in the source",
                                    line_num, code, raw_ddd, ddd_unit)
                    ddd_rows.append((
                        code, ddd_val, ddd_unit or None, adm_route or None, note,
                        rcode, ddd_in_mg(ddd_val, ddd_unit),
                        UNIT_CLASS.get((ddd_unit or "").strip().lower()),
                    ))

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
                    INSERT INTO who_atc_ddd (atc_code, ddd_value, ddd_unit, adm_route, note,
                                             route_code, ddd_mg, unit_class)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (atc_code, ddd_value, ddd_unit, adm_route, note) DO UPDATE SET
                        route_code = EXCLUDED.route_code,
                        ddd_mg     = EXCLUDED.ddd_mg,
                        unit_class = EXCLUDED.unit_class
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

            # Second pass: match on the base moiety.
            #
            # The query above compares names exactly, so "amoxicillin" links but
            # "Amoxicillin trihydrate" does not -- and Indian product data is
            # full of salt forms. salt_forms.base_moiety already knows how to
            # reduce one to the other, so reuse it rather than inventing a
            # second set of rules that could drift from the clinical engine.
            #
            # Ambiguity is respected exactly as above: an ATC name that maps to
            # more than one code, or a moiety that more than one ATC name
            # reduces to, is left unlinked rather than guessed. A wrong ATC code
            # would silently mis-fire every ATC-triggered NICE rule.
            cur.execute("SELECT atc_code, atc_name::text FROM who_atc_codes WHERE atc_level = 5")
            by_moiety: dict[str, set[str]] = {}
            for atc_code, atc_name in cur.fetchall():
                key = base_moiety(atc_name)
                if key:
                    by_moiety.setdefault(key, set()).add(atc_code)
            unambiguous = {k: next(iter(v)) for k, v in by_moiety.items() if len(v) == 1}

            cur.execute(
                """
                SELECT ingredient_id, COALESCE(preferred_name, generic_name)::text
                  FROM ingredients
                 WHERE atc_code IS NULL
                """
            )
            moiety_updates = [
                (unambiguous[base_moiety(name)], ing_id)
                for ing_id, name in cur.fetchall()
                if base_moiety(name) in unambiguous
            ]
            if moiety_updates:
                cur.executemany(
                    "UPDATE ingredients SET atc_code = %s WHERE ingredient_id = %s AND atc_code IS NULL",
                    moiety_updates,
                )
            linked_by_moiety = len(moiety_updates)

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

    with_mg = sum(1 for r in ddd_rows if r[6] is not None)
    summary = (
        f"WHO ATC import complete | codes={len(ordered_atc):,} | "
        f"ddds={len(ddd_rows):,} | ddd_mg={with_mg:,} | incomplete={incomplete_rows} | "
        f"skipped={skipped_rows} | bad_ddd={bad_ddd_rows} | "
        f"unmapped_routes={sorted(unmapped_routes)} | "
        f"linked_exact={linked_ingredients} | linked_moiety={linked_by_moiety} | "
        f"added_identifiers={added_identifiers}"
    )
    logger.info(summary)
    print(f"WHO ATC codes loaded     : {len(ordered_atc):,}")
    print(f"WHO DDD rows loaded      : {len(ddd_rows):,}")
    print(f"  with a mg equivalent   : {with_mg:,}")
    print(f"  missing unit or route  : {incomplete_rows}  (WHO publishes them that way; loaded, not dropped)")
    print(f"Skipped rows             : {skipped_rows}")
    print(f"Unreadable DDD values    : {bad_ddd_rows}")
    if unmapped_routes:
        print(f"Routes not in ROUTE_CODES: {sorted(unmapped_routes)}  <-- add them to the map")
    print(f"Ingredients linked (name): {linked_ingredients}")
    print(f"Ingredients linked (salt): {linked_by_moiety}")
    print(f"ATC identifiers added    : {added_identifiers}")
    print(f"Log written to           : {LOG_PATH}")


if __name__ == "__main__":
    csv_arg = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_CSV
    import_who_atc(csv_arg)