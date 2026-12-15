"""
The molecule list ARPA should actually cover, as a spreadsheet.

Why ranked by Indian brand count: there is no published "top 800 molecules
prescribed in India" list, and inventing one would be worse than useless. What
you do have is the NRCeS brand master -- the real Indian market. A molecule
sold under 180 brands is prescribed; one sold under 2 is not. That is a
defensible proxy, it is your own data, and no global competitor has it.

The sheet is both the target list and the gap tracker: every row says what
ARPA already knows about that molecule, so you can see coverage fall away as
you scroll down the list.

    .venv/bin/python scripts/build_priority_molecules.py
    .venv/bin/python scripts/build_priority_molecules.py --top 800 --out priority.xlsx
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402

import config  # noqa: E402

SQL = """
WITH brand_counts AS (
    SELECT pi.ingredient_id, COUNT(DISTINCT p.product_id) AS brands
      FROM product_ingredients pi
      JOIN drug_products p ON p.product_id = pi.product_id
     WHERE pi.is_active = TRUE
     GROUP BY pi.ingredient_id
),
atc_all AS (
    SELECT entity_id, STRING_AGG(DISTINCT identifier_value::text, ', ' ORDER BY identifier_value::text) AS codes,
           COUNT(DISTINCT identifier_value::text) AS n_codes
      FROM drug_identifiers
     WHERE entity_type = 'ingredient' AND identifier_type = 'ATC'
     GROUP BY entity_id
)
SELECT
    b.brands,
    i.ingredient_id,
    COALESCE(i.preferred_name, i.generic_name)::text          AS molecule,
    i.atc_code                                                AS primary_atc,
    COALESCE(a.codes, '')                                     AS all_atc_codes,
    COALESCE(a.n_codes, 0)                                    AS atc_code_count,
    LEFT(COALESCE(i.atc_code, ''), 1)                         AS atc_group,
    w.atc_name::text                                          AS atc_name,
    i.is_nti,
    EXISTS (SELECT 1 FROM ddi_evidence_rules d
             WHERE d.ingredient_a_id = i.ingredient_id OR d.ingredient_b_id = i.ingredient_id) AS has_ddi,
    EXISTS (SELECT 1 FROM ingredient_pk_mechanisms m WHERE m.ingredient_id = i.ingredient_id)  AS has_pk,
    EXISTS (SELECT 1 FROM ingredient_target_actions t WHERE t.ingredient_id = i.ingredient_id) AS has_pd,
    EXISTS (SELECT 1 FROM ingredient_organ_toxicity o WHERE o.ingredient_id = i.ingredient_id) AS has_organ,
    EXISTS (SELECT 1 FROM ingredient_renal_thresholds r WHERE r.ingredient_id = i.ingredient_id) AS has_renal,
    EXISTS (SELECT 1 FROM ingredient_qt_serotonin_registry q WHERE q.ingredient_id = i.ingredient_id) AS has_qt,
    EXISTS (SELECT 1 FROM ingredient_pregnancy_risks g WHERE g.ingredient_id = i.ingredient_id) AS has_pregnancy,
    EXISTS (SELECT 1 FROM ingredient_clinical_metadata c WHERE c.ingredient_id = i.ingredient_id) AS has_nrces
  FROM brand_counts b
  JOIN ingredients i   ON i.ingredient_id = b.ingredient_id
  LEFT JOIN atc_all a  ON a.entity_id = i.ingredient_id
  LEFT JOIN who_atc_codes w ON w.atc_code = i.atc_code
 ORDER BY b.brands DESC, molecule
 LIMIT %s
"""

CHECK_COLS = ["has_ddi", "has_pk", "has_pd", "has_organ",
              "has_renal", "has_qt", "has_pregnancy", "has_nrces"]
HEADERS = ["Rank", "Indian brands", "Molecule", "Primary ATC", "ATC class name",
           "ATC group", "All ATC codes", "ATC codes", "NTI",
           "DDI", "PK", "PD", "Organ", "Renal", "QT", "Pregnancy", "NRCeS",
           "Checks present", "Ingredient ID"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=800)
    ap.add_argument("--out", default="data_sources/priority_molecules.xlsx")
    args = ap.parse_args()

    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        print("openpyxl is not installed. Run:\n"
              "  .venv/bin/pip install openpyxl", file=sys.stderr)
        return 1

    with psycopg.connect(config.DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(SQL, (args.top,))
            rows = cur.fetchall()
            cols = [d.name for d in cur.description]

    if not rows:
        print("No rows. Is the brand data loaded?", file=sys.stderr)
        return 1

    wb = Workbook()
    ws = wb.active
    ws.title = "Priority molecules"

    head_fill = PatternFill("solid", fgColor="1E3A8A")
    head_font = Font(color="FFFFFF", bold=True)
    yes_fill = PatternFill("solid", fgColor="CAECC8")   # covered
    no_fill = PatternFill("solid", fgColor="F9BEBE")    # gap
    nti_font = Font(bold=True, color="A4111F")

    ws.append(HEADERS)
    for c in range(1, len(HEADERS) + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill = head_fill; cell.font = head_font
        cell.alignment = Alignment(horizontal="center", wrap_text=True)

    idx = {name: i for i, name in enumerate(cols)}
    totals = dict.fromkeys(CHECK_COLS, 0)

    for rank, r in enumerate(rows, start=1):
        present = sum(1 for c in CHECK_COLS if r[idx[c]])
        for c in CHECK_COLS:
            if r[idx[c]]:
                totals[c] += 1
        ws.append([
            rank, r[idx["brands"]], r[idx["molecule"]], r[idx["primary_atc"]] or "",
            r[idx["atc_name"]] or "", r[idx["atc_group"]] or "",
            r[idx["all_atc_codes"]], r[idx["atc_code_count"]],
            "NTI" if r[idx["is_nti"]] else "",
            *["Y" if r[idx[c]] else "" for c in CHECK_COLS],
            f"{present}/8", r[idx["ingredient_id"]],
        ])
        row = ws.max_row
        if r[idx["is_nti"]]:
            ws.cell(row=row, column=9).font = nti_font
        for n, c in enumerate(CHECK_COLS):
            cell = ws.cell(row=row, column=10 + n)
            cell.fill = yes_fill if r[idx[c]] else no_fill
            cell.alignment = Alignment(horizontal="center")

    widths = [6, 13, 30, 12, 34, 10, 26, 10, 6, 6, 5, 5, 7, 7, 5, 11, 8, 14, 16]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(HEADERS))}{ws.max_row}"

    # Second sheet: the gap, as a number per check.
    gs = wb.create_sheet("Coverage of this list")
    gs.append(["Check", "Covered", "Of", "Percent"])
    for c in range(1, 5):
        gs.cell(row=1, column=c).fill = head_fill
        gs.cell(row=1, column=c).font = head_font
    labels = {"has_ddi": "Drug interactions", "has_pk": "Enzyme / transporter (PK)",
              "has_pd": "Molecular targets (PD)", "has_organ": "Organ toxicity",
              "has_renal": "Kidney (eGFR)", "has_qt": "QT / serotonin",
              "has_pregnancy": "Pregnancy", "has_nrces": "NRCeS profile"}
    n = len(rows)
    for c in CHECK_COLS:
        gs.append([labels[c], totals[c], n, round(totals[c] / n * 100, 1)])
    gs.append([])
    gs.append(["Ranked by number of distinct Indian brands containing the molecule"])
    gs.append(["Source: NRCeS brand master in this database, not an external list"])
    for col, w in zip("ABCD", (28, 10, 8, 10)):
        gs.column_dimensions[col].width = w

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)

    print(f"{len(rows)} molecules written to {out}\n")
    print("coverage across this list:")
    for c in CHECK_COLS:
        print(f"  {totals[c] / n * 100:5.1f}%  {totals[c]:4}  {labels[c]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
