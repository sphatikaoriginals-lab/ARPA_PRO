"""
What does ARPA actually know, and about which drugs?

Nothing in the product answers this today. The audit says what it could not
check for one prescription; this says it for the whole database, which is the
number you need before deciding what data to import next -- and the number an
investor's clinician will work out for themselves within a minute.

    .venv/bin/python scripts/coverage_report.py
    .venv/bin/python scripts/coverage_report.py --csv coverage.csv
    .venv/bin/python scripts/coverage_report.py --nlem data_sources/nlem_2022.txt

The honest framing this is built around: 100% of WHO's 5,678 level-5 substances
is not a reachable target, and it is not the right one either. The reachable
target is complete coverage of the medicines Indian doctors actually write.
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402

import config  # noqa: E402

# Each check names the table it reads and the column that links it to an
# ingredient. A table that is missing is reported as missing, never as zero:
# "no rows" and "no table" mean very different things when you are deciding
# what to work on.
# kind "ingredient": one row per ingredient, count distinct ingredient_id.
# kind "pair":        ddi_evidence_rules, which links two ingredients.
# kind "rules":       nice_review_rules fires on ATC prefixes through a JSONB
#                     trigger_config, not on an ingredient id, so "ingredients
#                     covered" is not a meaningful number for it. Counting its
#                     rules instead is honest; inventing a percentage would not be.
CHECKS: list[tuple[str, str, str, str]] = [
    ("Drug interactions (DDI)",   "ddi_evidence_rules",               "pair",       ""),
    ("NICE NG5 review rules",     "nice_review_rules",                "rules",      ""),
    ("Enzyme / transporter (PK)", "ingredient_pk_mechanisms",         "ingredient", "ingredient_id"),
    ("Molecular targets (PD)",    "ingredient_target_actions",        "ingredient", "ingredient_id"),
    ("NRCeS clinical profile",    "ingredient_clinical_metadata",     "ingredient", "ingredient_id"),
    ("Organ toxicity",            "ingredient_organ_toxicity",        "ingredient", "ingredient_id"),
    ("Kidney (eGFR) thresholds",  "ingredient_renal_thresholds",      "ingredient", "ingredient_id"),
    ("QT / serotonin",            "ingredient_qt_serotonin_registry", "ingredient", "ingredient_id"),
    ("Pregnancy / lactation",     "ingredient_pregnancy_risks",       "ingredient", "ingredient_id"),
]

ATC_GROUPS = {
    "A": "Alimentary tract and metabolism", "B": "Blood and blood forming organs",
    "C": "Cardiovascular system", "D": "Dermatologicals",
    "G": "Genito-urinary and sex hormones", "H": "Systemic hormonal preparations",
    "J": "Anti-infectives for systemic use", "L": "Antineoplastic and immunomodulating",
    "M": "Musculo-skeletal system", "N": "Nervous system",
    "P": "Antiparasitic products", "R": "Respiratory system",
    "S": "Sensory organs", "V": "Various",
}

GRN, YEL, RED, DIM, BLD, RST = ("\033[32m", "\033[33m", "\033[31m",
                                "\033[2m", "\033[1m", "\033[0m")


def table_exists(cur: psycopg.Cursor, table: str) -> bool:
    cur.execute("SELECT to_regclass(%s) IS NOT NULL", (table,))
    row = cur.fetchone()
    return bool(row and row[0])


def column_exists(cur: psycopg.Cursor, table: str, column: str) -> bool:
    """Checked before building any SQL with the name, so a schema change is
    reported in one clear line instead of a traceback from inside psycopg."""
    cur.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM information_schema.columns
             WHERE table_name = %s AND column_name = %s
        )
        """,
        (table, column),
    )
    return bool(cur.fetchone()[0])


def bar(pct: float, width: int = 28) -> str:
    filled = int(round(pct / 100 * width))
    colour = GRN if pct >= 80 else YEL if pct >= 40 else RED
    return f"{colour}{'#' * filled}{DIM}{'.' * (width - filled)}{RST}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", help="also write the per-check numbers to this file")
    ap.add_argument("--nlem", help="file of NLEM generic names, one per line, to report separately")
    args = ap.parse_args()

    nlem: set[str] = set()
    if args.nlem:
        path = Path(args.nlem)
        if not path.exists():
            print(f"NLEM file not found: {path}", file=sys.stderr)
            return 1
        nlem = {l.strip().lower() for l in path.read_text().splitlines() if l.strip()}

    out_rows: list[dict] = []

    with psycopg.connect(config.DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM ingredients")
            total = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM ingredients WHERE atc_code IS NOT NULL")
            with_atc = cur.fetchone()[0]

            print(f"\n{BLD}ARPA clinical data coverage{RST}")
            print(f"  ingredients in the database : {total:,}")
            print(f"  carrying an ATC code        : {with_atc:,} "
                  f"({with_atc / total * 100:.1f}%)" if total else "")

            if nlem:
                cur.execute(
                    """
                    SELECT COUNT(*) FROM ingredients
                     WHERE LOWER(COALESCE(preferred_name, generic_name)::text) = ANY(%s)
                    """,
                    (list(nlem),),
                )
                nlem_present = cur.fetchone()[0]
                print(f"  NLEM molecules matched      : {nlem_present:,} of {len(nlem):,}")

            print(f"\n{BLD}Coverage by check{RST}  "
                  f"{DIM}(ingredients with at least one row){RST}\n")

            for label, table, kind, col in CHECKS:
                if not table_exists(cur, table):
                    print(f"  {RED}MISSING TABLE{RST}  {label}  {DIM}({table}){RST}")
                    out_rows.append({"check": label, "table": table, "status": "missing table",
                                     "covered": 0, "total": total, "percent": 0})
                    continue

                if kind == "rules":
                    cur.execute(f"SELECT COUNT(*) FROM {table}")  # noqa: S608
                    n = cur.fetchone()[0] or 0
                    print(f"  {DIM}{'(not per ingredient)':<28}{RST}    -     {n:5,}  {label}")
                    out_rows.append({"check": label, "table": table, "status": "rule count",
                                     "covered": n, "total": "", "percent": ""})
                    continue

                if kind == "pair":
                    cur.execute(
                        "SELECT COUNT(DISTINCT i) FROM ("
                        "  SELECT ingredient_a_id AS i FROM ddi_evidence_rules"
                        "  UNION SELECT ingredient_b_id FROM ddi_evidence_rules) u"
                    )
                else:
                    if not column_exists(cur, table, col):
                        print(f"  {RED}NO COLUMN{RST}      {label}  "
                              f"{DIM}({table}.{col} does not exist){RST}")
                        out_rows.append({"check": label, "table": table,
                                         "status": f"missing column {col}",
                                         "covered": 0, "total": total, "percent": 0})
                        continue
                    cur.execute(f"SELECT COUNT(DISTINCT {col}) FROM {table}")  # noqa: S608

                covered = cur.fetchone()[0] or 0
                pct = covered / total * 100 if total else 0.0
                print(f"  {bar(pct)} {pct:5.1f}%  {covered:5,}  {label}")
                out_rows.append({"check": label, "table": table, "status": "ok",
                                 "covered": covered, "total": total, "percent": round(pct, 1)})

            # Interaction coverage is the one that is really about pairs, not
            # drugs: a drug can have ten rules and still none with the drug it
            # is actually being prescribed beside.
            if table_exists(cur, "ddi_evidence_rules"):
                cur.execute("SELECT COUNT(*) FROM ddi_evidence_rules")
                print(f"\n  {DIM}DDI rules in total: {cur.fetchone()[0]:,} "
                      f"-- coverage of PAIRS is far lower than coverage of drugs{RST}")

            print(f"\n{BLD}Ingredients with an ATC code, by therapeutic group{RST}\n")
            cur.execute(
                """
                SELECT LEFT(atc_code, 1) AS grp, COUNT(*)
                  FROM ingredients WHERE atc_code IS NOT NULL
                 GROUP BY 1 ORDER BY 2 DESC
                """
            )
            for grp, n in cur.fetchall():
                print(f"  {grp}  {n:5,}  {ATC_GROUPS.get(grp, '?')}")

            cur.execute(
                "SELECT COUNT(*) FROM ingredients WHERE atc_code IS NULL"
            )
            print(f"\n  {YEL}{cur.fetchone()[0]:,} ingredients have no ATC code{RST} "
                  f"{DIM}- many are salt forms or names with several ATC codes,"
                  f" which the importer leaves unlinked on purpose{RST}")

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["check", "table", "status",
                                              "covered", "total", "percent"])
            w.writeheader(); w.writerows(out_rows)
        print(f"\n  written: {args.csv}")

    print(f"\n{DIM}  A low percentage here is not a bug. It is the number to quote"
          f" honestly,\n  and the list of what to import next.{RST}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
