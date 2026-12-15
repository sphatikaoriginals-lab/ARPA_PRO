"""
A one-molecule monograph, as a PDF, from what ARPA actually holds.

    .venv/bin/python scripts/molecule_report.py A10BA02
    .venv/bin/python scripts/molecule_report.py J01CR02 --out augmentin.pdf
    .venv/bin/python scripts/molecule_report.py --name metformin

Everything in the PDF comes from this database, with the citation ARPA stored
alongside it. Nothing is written from general knowledge, because a document
that looks like a monograph and reads like a monograph will be treated as one:
if a section is empty, the PDF says ARPA has no record rather than leaving a
confident-looking blank.

Two uses:
  - hand it to a clinician so they can review and sign off what ARPA knows
    about a molecule (the golden-set workflow needs exactly this)
  - see, molecule by molecule, where the data gaps actually are
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402

import config  # noqa: E402
import ruleset  # noqa: E402

NAVY = "#1e3a8a"
INK = "#111827"
MUTED = "#6b7280"
GAP_BG = "#fdeced"
OK_BG = "#f3f6fb"


def fetch(cur, sql, params):
    cur.execute(sql, params)
    return cur.fetchall()


def collect(cur, atc: str | None, name: str | None) -> dict:
    """Everything ARPA holds for one molecule."""
    if atc:
        cur.execute(
            """
            SELECT DISTINCT i.ingredient_id, COALESCE(i.preferred_name, i.generic_name)::text
              FROM ingredients i
              LEFT JOIN drug_identifiers d
                ON d.entity_type = 'ingredient' AND d.entity_id = i.ingredient_id
               AND d.identifier_type = 'ATC'
             WHERE i.atc_code = %s OR d.identifier_value::text = %s
             ORDER BY 2
            """,
            (atc, atc),
        )
    else:
        cur.execute(
            """
            SELECT ingredient_id, COALESCE(preferred_name, generic_name)::text
              FROM ingredients
             WHERE LOWER(generic_name::text) = LOWER(%s)
                OR LOWER(preferred_name::text) = LOWER(%s)
             ORDER BY 2
            """,
            (name, name),
        )
    ingredients = cur.fetchall()
    ids = [r[0] for r in ingredients]

    data: dict = {"atc": atc, "ingredients": ingredients, "ids": ids}
    if not ids:
        return data

    # the ATC entry itself, plus every DDD route
    if atc:
        data["atc_row"] = fetch(cur,
            "SELECT atc_code, atc_name::text, atc_level, parent_code FROM who_atc_codes WHERE atc_code = %s",
            (atc,))
        data["atc_path"] = fetch(cur,
            """
            SELECT atc_code, atc_name::text, atc_level FROM who_atc_codes
             WHERE %s LIKE atc_code || '%%' ORDER BY atc_level
            """, (atc,))
        data["ddd"] = fetch(cur,
            """
            SELECT ddd_value, ddd_unit, ddd_mg, adm_route, route_code, note
              FROM who_atc_ddd WHERE atc_code = %s ORDER BY route_code, note
            """, (atc,))
    else:
        data["atc_row"] = data["atc_path"] = data["ddd"] = []

    data["brands"] = fetch(cur,
        """
        SELECT p.brand_name::text, COALESCE(p.manufacturer, ''), COALESCE(p.dosage_form, '')
          FROM product_ingredients pi JOIN drug_products p ON p.product_id = pi.product_id
         WHERE pi.ingredient_id = ANY(%s) AND pi.is_active = TRUE
         ORDER BY p.brand_name LIMIT 40
        """, (ids,))
    cur.execute(
        "SELECT COUNT(DISTINCT p.product_id) FROM product_ingredients pi"
        " JOIN drug_products p ON p.product_id = pi.product_id"
        " WHERE pi.ingredient_id = ANY(%s) AND pi.is_active = TRUE", (ids,))
    data["brand_total"] = cur.fetchone()[0]

    data["organ"] = fetch(cur,
        """
        SELECT organ_system, risk_tier, subtype, mechanism, patient_modifiers,
               monitoring_guidance, evidence_source, ref_code
          FROM ingredient_organ_toxicity WHERE ingredient_id = ANY(%s)
         ORDER BY organ_system, risk_tier
        """, (ids,))

    data["ddi"] = fetch(cur,
        """
        SELECT CASE WHEN d.ingredient_a_id = ANY(%s) THEN b.generic_name::text
                    ELSE a.generic_name::text END AS other,
               d.severity, d.evidence_grade, d.pathway_or_class, d.actionability,
               d.expected_effect, d.clinical_management, d.ref_code
          FROM ddi_evidence_rules d
          JOIN ingredients a ON a.ingredient_id = d.ingredient_a_id
          JOIN ingredients b ON b.ingredient_id = d.ingredient_b_id
         WHERE d.ingredient_a_id = ANY(%s) OR d.ingredient_b_id = ANY(%s)
         ORDER BY CASE d.severity WHEN 'Contraindicated' THEN 1 WHEN 'Major' THEN 2
                                  WHEN 'Moderate' THEN 3 ELSE 4 END, other
        """, (ids, ids, ids))

    data["pk"] = fetch(cur,
        """
        SELECT pathway_type, pathway_name, role, potency_or_class, auc_change_band,
               is_nti, clinical_note, ref_code
          FROM ingredient_pk_mechanisms WHERE ingredient_id = ANY(%s)
         ORDER BY pathway_type, pathway_name, role
        """, (ids,))

    data["pd"] = fetch(cur,
        """
        SELECT t.target_name, t.target_class, a.action_type, a.match_method
          FROM ingredient_target_actions a
          JOIN biological_targets t ON t.target_id = a.target_id
         WHERE a.ingredient_id = ANY(%s)
         ORDER BY t.target_name LIMIT 40
        """, (ids,))

    data["renal"] = fetch(cur,
        """
        SELECT egfr_max_ml_min, severity, action_type, clinical_rationale,
               dosing_guidance, ref_code
          FROM ingredient_renal_thresholds WHERE ingredient_id = ANY(%s)
         ORDER BY egfr_max_ml_min
        """, (ids,))

    data["qt"] = fetch(cur,
        """
        SELECT syndrome_type, risk_category, burden_weight, mechanism,
               clinical_guidance, ref_code
          FROM ingredient_qt_serotonin_registry WHERE ingredient_id = ANY(%s)
        """, (ids,))

    data["pregnancy"] = fetch(cur,
        """
        SELECT risk_level, trimester_scope, fetal_risk_summary, lactation_note,
               clinical_management, ref_code
          FROM ingredient_pregnancy_risks WHERE ingredient_id = ANY(%s)
        """, (ids,))

    data["allergy"] = []
    cur.execute("SELECT to_regclass('allergy_classes') IS NOT NULL")
    if cur.fetchone()[0]:
        data["allergy"] = fetch(cur,
            """
            SELECT c.label, c.clinical_note, c.reviewed_by
              FROM allergy_classes c, ingredients i
             WHERE i.ingredient_id = ANY(%s) AND i.atc_code IS NOT NULL
               AND EXISTS (SELECT 1 FROM unnest(c.atc_prefixes) p WHERE i.atc_code LIKE p || '%%')
            """, (ids,))

    refs = {r[-1] for key in ("organ", "ddi", "pk", "renal", "qt", "pregnancy")
            for r in data.get(key, []) if r and r[-1]}
    data["refs"] = fetch(cur,
        "SELECT ref_code, title, organization, publication_year, citation_text, url"
        "  FROM scientific_references WHERE ref_code = ANY(%s) ORDER BY ref_code",
        (sorted(refs),)) if refs else []

    data["ruleset_version"] = ruleset.current(cur)
    return data


def build_pdf(data: dict, out: Path) -> int:
    try:
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_LEFT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import (KeepTogether, PageBreak, Paragraph,
                                        SimpleDocTemplate, Spacer, Table, TableStyle)
    except ImportError:
        print("reportlab is not installed. Run:\n  .venv/bin/pip install reportlab",
              file=sys.stderr)
        return 1

    ss = getSampleStyleSheet()
    H1 = ParagraphStyle("H1", parent=ss["Title"], fontSize=20, alignment=TA_LEFT,
                        textColor=colors.HexColor(INK), spaceAfter=2)
    SUB = ParagraphStyle("SUB", parent=ss["Normal"], fontSize=9.5,
                         textColor=colors.HexColor(MUTED), spaceAfter=10)
    H2 = ParagraphStyle("H2", parent=ss["Heading2"], fontSize=12.5,
                        textColor=colors.HexColor(NAVY), spaceBefore=14, spaceAfter=5)
    BODY = ParagraphStyle("BODY", parent=ss["Normal"], fontSize=9, leading=12.5)
    GAP = ParagraphStyle("GAP", parent=BODY, textColor=colors.HexColor("#a4111f"),
                         backColor=colors.HexColor(GAP_BG), borderPadding=6,
                         spaceBefore=2, spaceAfter=2)
    SMALL = ParagraphStyle("SMALL", parent=BODY, fontSize=8,
                           textColor=colors.HexColor(MUTED))

    def esc(t) -> str:
        """For values out of the database. Anything from a drug label or a
        clinical note can contain & or <, and reportlab reads the string as
        mini-HTML, so an unescaped ampersand breaks the whole paragraph."""
        return (str(t if t is not None else "")
                .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))

    def P(t, s=BODY):
        """For text written here, where the markup is intentional."""
        return Paragraph(str(t if t is not None else ""), s)

    def table(headers, rows, widths):
        t = Table([[P(f"<b>{esc(h)}</b>", SMALL) for h in headers]] +
                  [[P(esc(c), SMALL) for c in r] for r in rows],
                  colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(NAVY)),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d8dee9")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor(OK_BG)]),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        return t

    W = A4[0] - 34 * mm
    story: list = []
    names = ", ".join(n for _, n in data["ingredients"]) or "(not in ARPA)"
    atc_name = data["atc_row"][0][1] if data.get("atc_row") else ""

    story.append(P(esc(names.title()), H1))
    bits = [f"ATC {esc(data['atc'])}" if data.get("atc") else "",
            esc(atc_name), f"{data.get('brand_total', 0)} Indian brands"]
    story.append(P(" &nbsp;·&nbsp; ".join(b for b in bits if b), SUB))

    story.append(P(
        "Everything below is what the ARPA database holds for this molecule, with the "
        "citation stored alongside it. A section marked <b>no record</b> means ARPA has "
        "nothing on file &mdash; it is <b>not</b> a statement that there is no risk.", SMALL))
    story.append(Spacer(1, 6))

    def section(title, rows, headers, widths, mapper, empty_msg):
        story.append(P(title, H2))
        if rows:
            story.append(table(headers, [mapper(r) for r in rows], widths))
        else:
            story.append(P(f"<b>No record in ARPA.</b> {empty_msg}", GAP))

    # --- classification -----------------------------------------------
    if data.get("atc_path"):
        story.append(P("ATC classification", H2))
        story.append(table(["Level", "Code", "Name"],
                           [[str(r[2]), r[0], r[1]] for r in data["atc_path"]],
                           [W * .12, W * .18, W * .70]))

    if data.get("ddd"):
        story.append(P("Defined daily dose (WHO)", H2))
        story.append(table(["DDD", "Unit", "mg", "Route", "Note"],
                           [[str(r[0]), r[1] or "", str(r[2]) if r[2] else "", r[4] or r[3] or "", r[5] or ""]
                            for r in data["ddd"]],
                           [W * .12, W * .10, W * .12, W * .20, W * .46]))

    # --- ingredients and brands ----------------------------------------
    story.append(P("Ingredients in ARPA", H2))
    if data["ingredients"]:
        story.append(table(["Ingredient ID", "Name"],
                           [[i, n] for i, n in data["ingredients"]], [W * .35, W * .65]))
    else:
        story.append(P("<b>Not found.</b> No ingredient in ARPA maps to this code or name.", GAP))

    if data.get("brands"):
        shown = len(data["brands"])
        story.append(P(f"Indian brands ({data['brand_total']} total"
                       f"{', first %d shown' % shown if data['brand_total'] > shown else ''})", H2))
        story.append(table(["Brand", "Manufacturer", "Form"],
                           [[b, m, f] for b, m, f in data["brands"]],
                           [W * .36, W * .40, W * .24]))

    story.append(PageBreak())

    section("Adverse reactions and organ toxicity", data.get("organ", []),
            ["Organ system", "Risk tier", "Subtype", "Mechanism", "Monitoring", "Ref"],
            [W * .15, W * .14, W * .14, W * .22, W * .25, W * .10],
            lambda r: [r[0].title().replace("_", " "), r[1].replace("_", " ").title(),
                       r[2], r[3], r[5], r[7]],
            "Organ toxicity is held for 678 of 4,840 ingredients. Candidate source: OnSIDES (MIT licence).")

    section("Drug&ndash;drug interactions", data.get("ddi", []),
            ["With", "Severity", "Evidence", "Mechanism", "Action", "Management", "Ref"],
            [W * .15, W * .11, W * .09, W * .14, W * .11, W * .30, W * .10],
            lambda r: [r[0], r[1], r[2], r[3], r[4], r[6], r[7]],
            "Interaction rules are held for 102 of 4,840 ingredients. A missing pair is "
            "not a safe pair. Candidate sources: DDInter 2.0, the ONC high-priority list.")

    section("Pharmacokinetics &mdash; enzymes and transporters", data.get("pk", []),
            ["Pathway", "Name", "Role", "Potency", "AUC change", "NTI", "Ref"],
            [W * .12, W * .16, W * .12, W * .16, W * .16, W * .08, W * .10],
            lambda r: [r[0], r[1], r[2], r[3], r[4] or "", "Yes" if r[5] else "", r[7]],
            "PK mechanisms are held for 82 of 4,840 ingredients. Candidate source: "
            "the FDA table of substrates, inhibitors and inducers.")

    section("Pharmacodynamics &mdash; molecular targets", data.get("pd", []),
            ["Target", "Class", "Action", "Matched by"],
            [W * .40, W * .20, W * .22, W * .18],
            lambda r: [r[0], r[1] or "", r[2] or "", r[3] or ""],
            "Targets come from ChEMBL and cover 2,310 of 4,840 ingredients.")

    section("Kidney (eGFR) thresholds", data.get("renal", []),
            ["eGFR at or below", "Severity", "Action", "Dosing guidance", "Ref"],
            [W * .15, W * .13, W * .16, W * .46, W * .10],
            lambda r: [f"{r[0]:g}", r[1], r[2].replace("_", " ").title(), r[4], r[5]],
            "Kidney rules are held for 33 of 4,840 ingredients. This is the thinnest "
            "registry in ARPA and the one the prescribing pad foregrounds most.")

    section("QT prolongation and serotonin burden", data.get("qt", []),
            ["Syndrome", "Risk", "Weight", "Mechanism", "Guidance", "Ref"],
            [W * .16, W * .14, W * .09, W * .22, W * .29, W * .10],
            lambda r: [r[0].replace("_", " ").title(), r[1].replace("_", " ").title(),
                       str(r[2]), r[3], r[4], r[5]],
            "QT and serotonin entries are held for 52 of 4,840 ingredients. Absence from "
            "a QT list is never evidence that a drug does not prolong QT.")

    section("Pregnancy and lactation", data.get("pregnancy", []),
            ["Risk level", "Trimester", "Fetal risk", "Lactation", "Management", "Ref"],
            [W * .16, W * .12, W * .24, W * .18, W * .20, W * .10],
            lambda r: [r[0].replace("_", " ").title(), r[1], r[2], r[3] or "", r[4], r[5]],
            "Pregnancy records are held for 39 of 4,840 ingredients. Candidate sources: "
            "FDA labels; LactMed for lactation.")

    story.append(P("Allergy class membership", H2))
    if data.get("allergy"):
        story.append(table(["Class", "Basis", "Clinician reviewed"],
                           [[a[0], a[1], "Yes" if a[2] else "Not yet"] for a in data["allergy"]],
                           [W * .22, W * .58, W * .20]))
    else:
        story.append(P("<b>No record in ARPA.</b> This molecule is not in any allergy class "
                       "ARPA knows. Classes are keyed on ATC prefixes, so an ingredient with "
                       "no ATC code cannot be placed in one.", GAP))

    story.append(P("Food interactions", H2))
    story.append(P("<b>Not available.</b> ARPA holds no drug&ndash;food interaction data at all: "
                   "no such table exists in the schema. DDInter 2.0 publishes 857 drug&ndash;food "
                   "interactions and would be the source, but it is licensed CC BY-NC-SA, so it "
                   "can be used while prototyping and not in a product that is sold.", GAP))

    if data.get("refs"):
        story.append(P("References cited above", H2))
        for code, title, org, year, citation, url in data["refs"]:
            story.append(P(f"<b>{esc(code)}</b> &nbsp; {esc(citation or title)} "
                           f"&mdash; {esc(org)}{', ' + str(year) if year else ''}"
                           f"{'<br/>' + esc(url) if url else ''}", SMALL))
            story.append(Spacer(1, 3))

    story.append(Spacer(1, 14))
    story.append(P(
        f"Ruleset {esc(data['ruleset_version'])} &nbsp;·&nbsp; generated "
        f"{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} &nbsp;·&nbsp; "
        "ARPA_Pro is decision support. The prescriber decides. ARPA stores known risks only "
        "and never reports a medicine or a combination as safe.", SMALL))

    out.parent.mkdir(parents=True, exist_ok=True)
    SimpleDocTemplate(str(out), pagesize=A4,
                      leftMargin=17 * mm, rightMargin=17 * mm,
                      topMargin=15 * mm, bottomMargin=15 * mm,
                      title=f"ARPA monograph {data.get('atc') or names}",
                      author="ARPA_Pro").build(story)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("atc", nargs="?", help="ATC code, e.g. A10BA02")
    ap.add_argument("--name", help="molecule name instead of an ATC code")
    ap.add_argument("--out", help="output PDF path")
    args = ap.parse_args()
    if not args.atc and not args.name:
        ap.error("give an ATC code or --name")

    with psycopg.connect(config.DATABASE_URL) as conn:
        with conn.cursor() as cur:
            data = collect(cur, args.atc.upper() if args.atc else None, args.name)

    if not data["ids"]:
        print(f"Nothing in ARPA for {args.atc or args.name}.", file=sys.stderr)

    slug = (args.atc or args.name or "molecule").replace("/", "-")
    out = Path(args.out or f"data_sources/monographs/{slug}.pdf")
    rc = build_pdf(data, out)
    if rc:
        return rc

    counts = {k: len(data.get(k, [])) for k in
              ("ddi", "organ", "pk", "pd", "renal", "qt", "pregnancy", "allergy")}
    print(f"written: {out}")
    print("  " + "  ".join(f"{k}={v}" for k, v in counts.items()))
    empty = [k for k, v in counts.items() if not v]
    if empty:
        print(f"  no record for: {', '.join(empty)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
