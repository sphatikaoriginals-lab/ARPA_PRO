"""Checks on the reference data loaded by importers/import_duet_reference_data.py.

Run after that importer, or after any change to it:

    .venv/bin/python scripts/test_reference_data.py

These check that the data in the database still says what the source workbooks
say, and that the audit actually sees it. They do NOT judge the clinical
content: none of it is clinician reviewed.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402

import app  # noqa: E402
import config  # noqa: E402

GREEN, RED, DIM, OFF = "\033[32m", "\033[31m", "\033[2m", "\033[0m"
passed = failed = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"  {GREEN}PASS{OFF} {name}" + (f" {DIM}{detail}{OFF}" if detail else ""))
    else:
        failed += 1
        print(f"  {RED}FAIL{OFF} {name} {detail}")


def main() -> int:
    with psycopg.connect(config.DATABASE_URL) as conn, conn.cursor() as cur:
        def one(sql, *args):
            cur.execute(sql, args)
            row = cur.fetchone()
            return row[0] if row else None

        print("\n== The data is in the database ==")
        for table, least in [
            ("ingredient_nti_status", 50), ("ingredient_prodrug_activation", 15),
            ("ingredient_excretion_fraction", 120), ("ingredient_metabolic_fraction", 90),
            ("ingredient_gut_availability", 19), ("perpetrator_effect_strength", 13),
            ("ddi_observed_aucr", 90), ("ingredient_target_constants", 8000),
        ]:
            count = one(f"SELECT COUNT(*) FROM {app._safe_table(table)}")
            check(f"{table} loaded", count >= least, f"{count} rows")

        # A pathway ARPA already held from ICH M12 keeps its own reference; only
        # the pathways that are new to the database carry FDA_CYP_TABLE.
        check(
            "FDA CYP and transporter rows are in ingredient_pk_mechanisms",
            one("SELECT COUNT(*) FROM ingredient_pk_mechanisms WHERE ref_code = 'FDA_CYP_TABLE'") >= 300,
            f"{one('SELECT COUNT(*) FROM ingredient_pk_mechanisms')} rows in all",
        )
        check(
            "the ICH M12 rows ARPA already had were not overwritten",
            one("SELECT COUNT(*) FROM ingredient_pk_mechanisms WHERE POSITION('ICH_M12' IN ref_code) > 0") >= 90,
        )

        print("\n== Every published estimate is kept, not just the last one ==")
        spread = one(
            """
            SELECT COUNT(*) FROM ingredient_metabolic_fraction f
            JOIN ingredients i USING (ingredient_id)
            WHERE i.generic_name = 'Midazolam' AND f.enzyme = 'CYP3A4' AND f.route = 'IV'
            """
        )
        check("midazolam CYP3A4 IV keeps all five estimates", spread == 5, f"{spread} rows")
        check(
            "and they differ, so one did not overwrite the rest",
            (one(
                """
                SELECT MAX(fm) - MIN(fm) FROM ingredient_metabolic_fraction f
                JOIN ingredients i USING (ingredient_id)
                WHERE i.generic_name = 'Midazolam' AND f.enzyme = 'CYP3A4' AND f.route = 'IV'
                """
            ) or 0) > 0.2,
        )

        print("\n== An NTI drug with no CYP row is still flagged NTI ==")
        for drug in ("Lithium", "Levothyroxine", "Digitoxin", "Vancomycin"):
            ing_id = one("SELECT ingredient_id FROM ingredients WHERE generic_name = %s", drug)
            if ing_id is None:
                check(f"{drug} is in the database", False, "not an ARPA ingredient")
                continue
            has_pk = one("SELECT COUNT(*) FROM ingredient_pk_mechanisms WHERE ingredient_id = %s", ing_id)
            seen = app.get_nti_ingredients(cur, [ing_id])
            check(f"{drug} reads as NTI", ing_id in seen, f"CYP/transporter rows: {has_pk}")

        print("\n== Nothing claims to be clinician reviewed ==")
        for table in ("ingredient_nti_status", "ingredient_metabolic_fraction",
                      "ingredient_target_constants", "ddi_observed_aucr"):
            unreviewed = one(
                f"SELECT COUNT(*) FROM {app._safe_table(table)} WHERE reviewed_by IS NOT NULL"
            )
            check(f"{table} keeps reviewed_by NULL", unreviewed == 0, f"{unreviewed} claim review")

        print("\n== Measured constants keep what they are ==")
        check(
            "a 'tested, nothing found' row is kept rather than dropped",
            one("SELECT COUNT(*) FROM ingredient_target_constants WHERE value IS NULL") > 1000,
        )
        check(
            "rows the sheet marked for a human eye are flagged",
            one("SELECT COUNT(*) FROM ingredient_target_constants WHERE needs_human_check") >= 200,
        )
        check(
            "every constant names its source",
            one("SELECT COUNT(*) FROM ingredient_target_constants WHERE COALESCE(source, '') = ''") == 0,
        )

        print("\n== Every row points at a real ingredient ==")
        for table in ("ingredient_nti_status", "ingredient_excretion_fraction",
                      "ingredient_metabolic_fraction", "ingredient_target_constants"):
            orphans = one(
                f"""
                SELECT COUNT(*) FROM {app._safe_table(table)} t
                LEFT JOIN ingredients i USING (ingredient_id)
                WHERE i.ingredient_id IS NULL
                """
            )
            check(f"{table} has no orphan rows", orphans == 0, f"{orphans} orphans")

        print("\n== The audit sees the new PK data ==")
        omeprazole = one("SELECT ingredient_id FROM ingredients WHERE generic_name = 'Omeprazole'")
        rows = app.get_pk_mechanisms_map(cur, [omeprazole]).get(omeprazole, [])
        check(
            "omeprazole carries its FDA CYP2C19 roles",
            {(m["pathway_name"], m["role"]) for m in rows} >= {("CYP2C19", "inhibitor"), ("CYP2C19", "substrate")},
            f"{len(rows)} pathway rows",
        )

    print(f"\n  {passed} passed, {failed} failed\n")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
