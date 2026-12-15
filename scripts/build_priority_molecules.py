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
    .venv/bin/python scripts/build_priority_molecules.py --top 800
    .venv/bin/python scripts/build_priority_molecules.py --format xlsx

Writes an Apple Numbers file by default. Numbers also opens .xlsx directly, so
--format xlsx is there for anyone who wants to send the sheet to someone on
Excel or Google Sheets.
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
    -- Narrow therapeutic index is not a column on ingredients: app.py derives
    -- it as "any of this ingredient's PK mechanisms is flagged NTI". Same rule
    -- here, so the sheet and the engine never disagree.
    EXISTS (SELECT 1 FROM ingredient_pk_mechanisms k
             WHERE k.ingredient_id = i.ingredient_id AND k.is_nti) AS is_nti,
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
    ap.add_argument("--format", choices=["numbers", "xlsx"], default="numbers")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    ext = "numbers" if args.format == "numbers" else "xlsx"
    out = Path(args.out or f"data_sources/priority_molecules.{ext}")

    with psycopg.connect(config.DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(SQL, (args.top,))
            rows = cur.fetchall()
            cols = [d.name for d in cur.description]

    if not rows:
        print("No rows. Is the brand data loaded?", file=sys.stderr)
        return 1

    idx = {name: i for i, name in enumerate(cols)}
    totals = dict.fromkeys(CHECK_COLS, 0)
    table: list[list] = [HEADERS]
    for rank, r in enumerate(rows, start=1):
        present = sum(1 for c in CHECK_COLS if r[idx[c]])
        for c in CHECK_COLS:
            if r[idx[c]]:
                totals[c] += 1
        table.append([
            rank, r[idx["brands"]], r[idx["molecule"]], r[idx["primary_atc"]] or "",
            r[idx["atc_name"]] or "", r[idx["atc_group"]] or "",
            r[idx["all_atc_codes"]], r[idx["atc_code_count"]],
            "NTI" if r[idx["is_nti"]] else "",
            *["Y" if r[idx[c]] else "" for c in CHECK_COLS],
            f"{present}/8", r[idx["ingredient_id"]],
        ])

    n = len(rows)
    labels = {"has_ddi": "Drug interactions", "has_pk": "Enzyme / transporter (PK)",
              "has_pd": "Molecular targets (PD)", "has_organ": "Organ toxicity",
              "has_renal": "Kidney (eGFR)", "has_qt": "QT / serotonin",
              "has_pregnancy": "Pregnancy", "has_nrces": "NRCeS profile"}
    cov_rows = [["Check", "Covered", "Of", "Percent"]] + [
        [labels[c], totals[c], n, round(totals[c] / n * 100, 1)] for c in CHECK_COLS
    ] + [
        [],
        ["Ranked by the number of distinct Indian brands containing the molecule"],
        ["Source: the NRCeS brand master in this database, not an external list"],
    ]

    if args.format == "numbers":
        rc = write_numbers(out, table, cov_rows)
    else:
        rc = write_xlsx(out, table, cov_rows)
    if rc:
        return rc

    print(f"{n} molecules written to {out}\n")
    print("coverage across this list:")
    for c in CHECK_COLS:
        print(f"  {totals[c] / n * 100:5.1f}%  {totals[c]:4}  {labels[c]}")
    return 0


def write_numbers(out: Path, table: list[list], cov_rows: list[list]) -> int:
    try:
        from numbers_parser import Document, RGB, Style
    except ImportError:
        print("numbers-parser is not installed. Run:\n"
              "  .venv/bin/pip install numbers-parser\n"
              "Or write an Excel file instead, which Numbers also opens:\n"
              "  .venv/bin/python scripts/build_priority_molecules.py --format xlsx",
              file=sys.stderr)
        return 1

    doc = Document()
    sheet = doc.sheets[0]
    sheet.name = "Priority molecules"
    t = sheet.tables[0]
    t.name = "Molecules"

    head = Style(bg_color=RGB(30, 58, 138), font_color=RGB(255, 255, 255), bold=True)
    covered = Style(bg_color=RGB(202, 236, 200))
    gap = Style(bg_color=RGB(249, 190, 190))
    nti = Style(font_color=RGB(164, 17, 31), bold=True)

    while t.num_rows < len(table):
        t.add_row()
    while t.num_cols < len(table[0]):
        t.add_column()

    check_start = 9  # first of the eight Y/blank columns
    for ri, row in enumerate(table):
        for ci, val in enumerate(row):
            t.write(ri, ci, val)
            if ri == 0:
                t.set_cell_style(ri, ci, head)
            elif check_start <= ci < check_start + len(CHECK_COLS):
                t.set_cell_style(ri, ci, covered if val == "Y" else gap)
            elif ci == 8 and val == "NTI":
                t.set_cell_style(ri, ci, nti)

    # add_sheet returns None in numbers-parser, so take the sheet it appended.
    doc.add_sheet("Coverage of this list", table_name="Coverage",
                  num_rows=max(len(cov_rows), 2), num_cols=4)
    ct = doc.sheets[-1].tables[0]
    while ct.num_rows < len(cov_rows):
        ct.add_row()
    while ct.num_cols < 4:
        ct.add_column()
    for ri, row in enumerate(cov_rows):
        for ci, val in enumerate(row):
            ct.write(ri, ci, val)
            if ri == 0:
                ct.set_cell_style(ri, ci, head)

    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    return 0


def write_xlsx(out: Path, table: list[list], cov_rows: list[list]) -> int:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        print("openpyxl is not installed. Run:\n"
              "  .venv/bin/pip install openpyxl", file=sys.stderr)
        return 1

    wb = Workbook()
    ws = wb.active
    ws.title = "Priority molecules"

    head_fill = PatternFill("solid", fgColor="1E3A8A")
    head_font = Font(color="FFFFFF", bold=True)
    yes_fill = PatternFill("solid", fgColor="CAECC8")   # covered
    no_fill = PatternFill("solid", fgColor="F9BEBE")    # gap
    nti_font = Font(bold=True, color="A4111F")
    check_start = 10  # 1-based column of the first Y/blank check

    for row in table:
        ws.append(row)
    for c in range(1, len(table[0]) + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill = head_fill; cell.font = head_font
        cell.alignment = Alignment(horizontal="center", wrap_text=True)

    for r in range(2, ws.max_row + 1):
        if ws.cell(row=r, column=9).value == "NTI":
            ws.cell(row=r, column=9).font = nti_font
        for n in range(len(CHECK_COLS)):
            cell = ws.cell(row=r, column=check_start + n)
            cell.fill = yes_fill if cell.value == "Y" else no_fill
            cell.alignment = Alignment(horizontal="center")

    widths = [6, 13, 30, 12, 34, 10, 26, 10, 6, 6, 5, 5, 7, 7, 5, 11, 8, 14, 16]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(table[0]))}{ws.max_row}"

    gs = wb.create_sheet("Coverage of this list")
    for row in cov_rows:
        gs.append(row)
    for c in range(1, 5):
        gs.cell(row=1, column=c).fill = head_fill
        gs.cell(row=1, column=c).font = head_font
    for col, w in zip("ABCD", (28, 10, 8, 10)):
        gs.column_dimensions[col].width = w

    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
