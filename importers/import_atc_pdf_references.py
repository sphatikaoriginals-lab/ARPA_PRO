#!/usr/bin/env python3
"""Load the six ARPA_Pro reference PDFs into Postgres.

    .venv/bin/python importers/import_atc_pdf_references.py [--dry-run]

What goes in, and what it is allowed to do:

  * atc_safety_cards      479 cards from three PDFs (380 unique codes).
                          Reference text only. The sources say in their own
                          words that most rows are general pharmacology
                          knowledge and were not checked line by line, so no
                          card drives a severity anywhere.
  * atc_excipient_allergens  The food/excipient allergen tables. These DO fire
                          alerts, because they are read off product labels and
                          a peanut allergy against an arachis oil enema is a
                          real contraindication. The rows are written out here
                          verbatim rather than scraped, so each one can be
                          checked against the PDF by eye: a wrapped table cell
                          silently attaching "contraindicated" to the wrong ATC
                          code is a harm this importer must not be able to do.
  * ingredient_candidates 214 medicines missing from the ARPA India list, as a
                          worklist. NOT loaded into ingredients: a name that
                          resolves with nothing behind it makes every check
                          read "no rule matched", which looks like "safe".
  * hepatic_model_*       The liver model's protein and gate tables. The source
                          calls itself uncalibrated and not validated clinical
                          software; these describe an engine not yet built.

Re-runnable: each loader clears its own rows for the documents it loads.
Nothing here is clinician reviewed (reviewed_by is NULL on every row).
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg

import config

PDF_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "data_sources", "reference", "pdf")

CARD_PDFS = [
    ("1.pdf", "ATC drug safety reference, A01A and A02A (15 Dec 2026)"),
    ("ATC_Drug_Safety_Reference_Part2_A02-A07.pdf",
     "ATC drug safety reference part 2, A02-A07 (15 Dec 2026)"),
    ("ATC_Drug_Reference_Complete_Oral_Injectable.pdf",
     "ATC drug reference, oral and injectable, A01-A07 (15 Dec 2026)"),
]
MISSING_PDF = ("ARPA_Pro_missing_medicines_ATC.pdf",
               "Allopathic medicines missing from the ARPA_Pro India list (15 Dec 2026)")
LIVER_PDF = ("ARPA_Pro liver toxicity reference.pdf",
             "ARPA_Pro hepatic toxicity reference (18 Dec 2026)")


# --------------------------------------------------------------------------
# PDF text
# --------------------------------------------------------------------------
def pdf_text(filename: str) -> str:
    import pypdf

    path = os.path.join(PDF_DIR, filename)
    reader = pypdf.PdfReader(path)
    return "\n".join(page.extract_text() or "" for page in reader.pages)


# --------------------------------------------------------------------------
# Drug cards
# --------------------------------------------------------------------------
CARD_HEADER = re.compile(r"^(A\d{2}[A-Z]{2}\d{2})  +(.+)$", re.M)
CARD_LABELS = ["Route", "Ingredients", "ADRs", "Drug interactions (DDI)", "PK/PD",
               "Organ toxicity", "Food allergy", "Food-drug interaction", "Source"]
CARD_FIELD = {
    "Route": "route", "Ingredients": "ingredients_text", "ADRs": "adrs",
    "Drug interactions (DDI)": "ddi_text", "PK/PD": "pk_pd",
    "Organ toxicity": "organ_toxicity", "Food allergy": "food_allergy",
    "Food-drug interaction": "food_interaction", "Source": "source_text",
}
STATUS_SUFFIXES = ("Ingredients: full list", "Ingredients: partial list",
                   "Ingredients: source seen", "Ingredients: not confirmed",
                   "Ingredients: none confirmed", "Limited data")
GRADE_SUFFIXES = ("Evidence A", "Evidence B", "Evidence C")


def _clean_card_text(text: str) -> str:
    text = re.sub(r"^.{0,130}Clinical decisions need the current local label\.\s*\d+\s*$",
                  "", text, flags=re.M)
    # Section labels the PDF wrapped over two or three lines, put back on one.
    # Each keeps its own leading newline so it still starts a line.
    for wrapped, flat in (
        ("Drug\ninteractions\n(DDI)\n", "\nDrug interactions (DDI) "),
        ("Food-drug\ninteraction\n", "\nFood-drug interaction "),
        ("Organ\ntoxicity\n", "\nOrgan toxicity "),
        ("Food\nallergy\n", "\nFood allergy "),
    ):
        text = text.replace(wrapped, flat)
    return text


def parse_cards(filename: str) -> list[dict]:
    text = _clean_card_text(pdf_text(filename))
    headers = list(CARD_HEADER.finditer(text))
    cards = []
    for i, m in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        body = text[m.end():end]
        name, status, grade = m.group(2).strip(), None, None
        for suffix in GRADE_SUFFIXES:
            if name.endswith(suffix):
                grade, name = suffix, name[: -len(suffix)].strip()
                break
        for suffix in STATUS_SUFFIXES:
            if name.endswith(suffix):
                status, name = suffix, name[: -len(suffix)].strip()
                break

        # Where each section starts. The label must sit at the start of a line
        # and be followed by whitespace -- "(DDI)" ends in a bracket, so a \b
        # here would never match and the DDI text would land under ADRs.
        marks = []
        for label in CARD_LABELS:
            found = re.search(r"^" + re.escape(label) + r"(?=\s|$)", body, re.M)
            if found:
                marks.append((found.start(), found.end(), label))
        marks.sort()

        card = {"atc_code": m.group(1), "drug_name": name, "status_note": status,
                "evidence_grade": grade}
        for j, (_, field_start, label) in enumerate(marks):
            stop = marks[j + 1][0] if j + 1 < len(marks) else len(body)
            value = " ".join(body[field_start:stop].split())
            card[CARD_FIELD[label]] = value or None
        cards.append(card)
    return cards


def load_cards(cur) -> tuple[int, int]:
    written, thin = 0, 0
    for filename, label in CARD_PDFS:
        cur.execute("DELETE FROM atc_safety_cards WHERE source_document = %s", (label,))
        for card in parse_cards(filename):
            filled = sum(1 for f in CARD_FIELD.values() if card.get(f))
            if filled < 4:
                # Never store a card that came out of the parser half-read.
                thin += 1
                print(f"  SKIPPED thin card {card['atc_code']} in {filename} "
                      f"({filled} fields)", file=sys.stderr)
                continue
            cur.execute(
                """
                INSERT INTO atc_safety_cards
                    (atc_code, drug_name, status_note, evidence_grade, route,
                     ingredients_text, adrs, ddi_text, pk_pd, organ_toxicity,
                     food_allergy, food_interaction, source_text, source_document)
                VALUES (%(atc_code)s, %(drug_name)s, %(status_note)s, %(evidence_grade)s,
                        %(route)s, %(ingredients_text)s, %(adrs)s, %(ddi_text)s, %(pk_pd)s,
                        %(organ_toxicity)s, %(food_allergy)s, %(food_interaction)s,
                        %(source_text)s, %(source_document)s)
                ON CONFLICT (atc_code, source_document, drug_name) DO NOTHING
                """,
                {**{f: None for f in CARD_FIELD.values()}, **card, "source_document": label},
            )
            if cur.rowcount == 0:
                # A card that silently does not land is a card the doctor will
                # never see. Stop rather than report a count that looks fine.
                raise SystemExit(
                    f"card {card['atc_code']} '{card['drug_name']}' from {filename} "
                    f"was not written -- the key is dropping a real card")
            written += cur.rowcount
    return written, thin


# --------------------------------------------------------------------------
# Excipient and food allergens
#
# Written out as the PDFs print them. Each tuple is
#   (allergen, confidence, action, [atc codes], note)
# and the note is the PDF's own "Why" text for that row.
# --------------------------------------------------------------------------
PATIENT_TERMS = {
    "Peanut": ["peanut", "peanuts", "groundnut", "arachis", "moongfali"],
    "Soy": ["soy", "soya", "soybean", "lecithin"],
    "Soy or egg": ["soy", "soya", "egg", "lecithin"],
    "Milk protein": ["milk", "casein", "dairy", "milk protein"],
    "Milk, lactose traces": ["milk", "lactose", "dairy", "casein"],
    "Sesame": ["sesame", "til", "gingelly"],
    "Wheat or coeliac disease": ["wheat", "gluten", "coeliac", "celiac", "atta"],
    "Linseed": ["linseed", "flaxseed", "flax", "alsi"],
    "Psyllium": ["psyllium", "isabgol", "ispaghula"],
    "Gelatin": ["gelatin", "gelatine", "alpha-gal", "beef", "pork", "red meat"],
    "Daisy family (ragweed)": ["ragweed", "daisy", "chrysanthemum", "asteraceae"],
    "Liquorice": ["liquorice", "licorice", "mulethi"],
    "Mint, menthol": ["mint", "menthol", "peppermint", "pudina"],
    "Corn": ["corn", "maize", "makka", "corn starch"],
    "Pectin": ["pectin", "cashew", "pistachio"],
    "Yeast": ["yeast", "baker's yeast"],
    "Sulfite": ["sulfite", "sulphite", "metabisulfite"],
    "Penicillin": ["penicillin", "amoxicillin", "amoxycillin", "ampicillin"],
    "Shellfish": ["shellfish", "prawn", "shrimp", "crab", "iodine"],
    "Castor oil": ["castor", "castor oil", "arandi"],
}

BIG = "ATC drug reference, oral and injectable, A01-A07 (15 Dec 2026)"
A01 = "ATC drug safety reference, A01A and A02A (15 Dec 2026)"
PART2 = "ATC drug safety reference part 2, A02-A07 (15 Dec 2026)"

ALLERGEN_ROWS: list[tuple[str, str, str, str, list[str], str]] = [
    # --- the big A01-A07 reference, "Confirmed" column -------------------
    (BIG, "Peanut", "confirmed", "contraindicated", ["A06AG06"],
     "Arachis oil enema is peanut oil: contraindicated."),
    (BIG, "Peanut", "confirmed", "monitor", ["A04AA55"],
     "Akynzeo: monitor closely."),
    (BIG, "Peanut", "likely", "ask",
     ["A03AX15", "A06AB53", "A05BA10"],
     "Likely, check the pack: peppermint oil capsules (A03AX15), A06AB53, and "
     "A05BA10 through cross-reaction with soy."),
    (BIG, "Soy", "confirmed", "contraindicated", ["A06AG06"],
     "Arachis oil enema: contraindicated."),
    (BIG, "Soy", "confirmed", "monitor", ["A07AA12"],
     "Soy lecithin in fidaxomicin."),
    (BIG, "Soy", "confirmed", "trace_possible", ["A04AA55"],
     "Possible trace in Akynzeo."),
    (BIG, "Soy", "likely", "ask",
     ["A05BA10", "A07AA13", "A04AD14", "A06AG10", "A01AB22"],
     "Likely, check the pack: phospholipids (A05BA10), rifamycin (A07AA13), "
     "IV emulsion (A04AD14), A06AG10, A01AB22."),
    (BIG, "Milk protein", "confirmed", "contraindicated", ["A01AB09"],
     "Miconazole buccal tablet (Oravig) contains milk protein concentrate: "
     "contraindicated."),
    (BIG, "Milk protein", "likely", "ask", ["A01AA51", "A06AD11", "A06AD12"],
     "Likely, check the pack: CPP-ACP contains casein (A01AA51); A06AD11 and "
     "A06AD12 are made from lactose."),
    (BIG, "Milk, lactose traces", "confirmed", "trace_possible",
     ["A02BA04", "A03AA04", "A03AA07", "A03AB02", "A03AD02", "A03BA03", "A03BB01",
      "A03FA01", "A03FA03", "A04AD12", "A07DA01", "A07EA06", "A07EA07"],
     "Lactose filler, or made from lactose. The concern is severe milk-protein "
     "allergy; lactose intolerance is a separate issue."),
    (BIG, "Sesame", "confirmed", "contraindicated", ["A04AD10"],
     "Dronabinol capsules contain sesame oil: contraindicated."),
    (BIG, "Sesame", "likely", "ask", ["A01AB17"],
     "Likely, check the pack: metronidazole dental gel."),
    (BIG, "Wheat or coeliac disease", "likely", "contraindicated", ["A06AC07"],
     "Wheat fibre: contraindicated. None was confirmed in the source's own search."),
    (BIG, "Wheat or coeliac disease", "likely", "ask",
     ["A03AX12", "A04AD05", "A06AC03"],
     "Likely, check the pack: present in some brands."),
    (BIG, "Linseed", "likely", "contraindicated", ["A06AC05", "A06AC55"],
     "Linseed is the active ingredient, so an allergy to it rules the drug out. "
     "The source states the ingredient; the contraindication is ARPA reading that fact."),
    (BIG, "Psyllium", "confirmed", "contraindicated", ["A06AC01"],
     "The active ingredient is itself an allergen, so an allergy to it rules the "
     "drug out. The source states this; the contraindication is ARPA reading that fact."),
    (BIG, "Psyllium", "likely", "ask", ["A06AC51"],
     "Likely, check the pack."),
    (BIG, "Gelatin", "confirmed", "ask",
     ["A01AC01", "A02BA04", "A02BC01", "A02BD14", "A02BD17", "A03AA07", "A04AA55",
      "A04AD10", "A05AA02", "A06AX01"],
     "Capsule shell, or the main base in the glycerol suppository; usually beef "
     "or pork. Matters in alpha-gal syndrome."),
    (BIG, "Gelatin", "likely", "ask", ["A02BX08"],
     "Likely, check the pack: sulglicotide is made from pig tissue. Most other "
     "capsules also have a gelatin shell."),
    (BIG, "Daisy family (ragweed)", "likely", "ask", ["A05BA03"],
     "Likely, check the pack: silymarin."),
    (BIG, "Liquorice", "likely", "ask",
     ["A02BX01", "A02BX09", "A02BX51", "A02BX71", "A05BA08"],
     "Likely, check the pack."),
    (BIG, "Mint, menthol", "likely", "ask", ["A03AX15"],
     "Likely, check the pack: peppermint oil. Also a flavour in several A01 products."),
    (BIG, "Corn", "confirmed", "high_sensitivity_only",
     ["A02BA01", "A02BA03", "A02BX02", "A03AA07", "A05AA02", "A07DA01", "A07EA07"],
     "Corn starch; relevant only in high sensitivity."),
    (BIG, "Corn", "likely", "high_sensitivity_only", ["A02BC01", "A02BC02", "A02BC05"],
     "Likely, check the pack: expected in the sugar spheres of many A02BC "
     "capsules, though not stated on the label."),
    (BIG, "Sulfite", "confirmed", "contraindicated", ["A03AD02"],
     "Drotaverine injection: contraindicated. Not a food allergy."),
    (BIG, "Sulfite", "likely", "ask", ["A01AD01", "A05BA09"],
     "Likely, check the pack: preservative in some injections and solutions."),
    (BIG, "Penicillin", "confirmed", "ask", ["A02BD14", "A02BD17"],
     "Contains a penicillin. The source lists this under \"not a food allergy, but "
     "ask\", not as a contraindication; ARPA's penicillin allergy class covers the "
     "amoxicillin in these packs directly."),
    (BIG, "Penicillin", "likely", "ask",
     ["A02BD01", "A02BD03", "A02BD04", "A02BD05", "A02BD06", "A02BD07", "A02BD10",
      "A02BD11", "A02BD12", "A02BD13", "A02BD15", "A02BD16"],
     "Likely: H. pylori regimens that usually include amoxicillin. Check the pack."),

    # --- 1.pdf, the A01A and A02A codes ----------------------------------
    (A01, "Milk protein", "confirmed", "contraindicated", ["A01AB09"],
     "Oravig contains milk protein concentrate and is contraindicated."),
    (A01, "Milk protein", "confirmed", "ask", ["A01AA51", "A01AB22", "A01AC03"],
     "CPP-ACP fluoride products contain casein. Lactose fillers may carry traces "
     "of milk protein."),
    (A01, "Sesame", "confirmed", "ask", ["A01AB17"],
     "A metronidazole dental gel uses a sesame oil base (evidence B: confirm for "
     "the brand)."),
    (A01, "Soy or egg", "likely", "ask", ["A01AB22"],
     "One generic doxycycline 20 mg tablet lists lecithin; its source must be checked."),
    (A01, "Gelatin", "confirmed", "ask", ["A01AC01", "A01AD07"],
     "Paste base; beef, pork or fish. Matters in alpha-gal syndrome."),
    (A01, "Pectin", "likely", "ask", ["A01AC01", "A01AD07", "A02AB03"],
     "Paste or gel base. Rare, with cashew or pistachio cross-reaction."),
    (A01, "Yeast", "likely", "ask", ["A01AD08"],
     "Theoretical: the protein is made in baker's yeast."),
    (A01, "Sulfite", "confirmed", "ask", ["A01AD01", "A01AD06"],
     "Preservative in some solutions; A01AD06 possibly."),
    (A01, "Shellfish", "confirmed", "not_a_reason", ["A01AB15"],
     "Not a reason to avoid: shellfish allergy is not iodine allergy."),

    # --- part 2, A02 to A07 ----------------------------------------------
    (PART2, "Peanut", "confirmed", "contraindicated", ["A06AG06"],
     "Arachis oil enema is peanut oil: contraindicated."),
    (PART2, "Peanut", "confirmed", "monitor", ["A04AA55"],
     "Akynzeo: monitor closely."),
    (PART2, "Soy", "confirmed", "contraindicated", ["A06AG06"],
     "Contraindicated with arachis oil enema."),
    (PART2, "Soy", "confirmed", "ask", ["A07AA12", "A04AA55", "A04AD10"],
     "Soy lecithin in fidaxomicin; possible trace in Akynzeo; lecithin of "
     "unstated source in one dronabinol generic."),
    (PART2, "Sesame", "confirmed", "contraindicated", ["A04AD10"],
     "Dronabinol capsules contain sesame oil: contraindicated."),
    (PART2, "Milk, lactose traces", "confirmed", "trace_possible",
     ["A02BA04", "A03AA04", "A03AA07", "A03AB02", "A03BA03", "A03BB01", "A03FA01",
      "A03FA03", "A06AD11", "A06AD61", "A07DA01"],
     "Lactose filler, or made from lactose. The concern is severe milk-protein allergy."),
    (PART2, "Gelatin", "confirmed", "ask",
     ["A02BA04", "A02BC01", "A02BD14", "A02BD17", "A03AA07", "A04AA55", "A04AD10",
      "A05AA02", "A06AX01"],
     "Capsule shell, or main base in the glycerol suppository. Beef or pork; "
     "matters in alpha-gal syndrome."),
    (PART2, "Psyllium", "confirmed", "contraindicated", ["A06AC01"],
     "The active ingredient is itself an allergen, so an allergy to it rules the drug out."),
    (PART2, "Corn", "confirmed", "high_sensitivity_only",
     ["A02BA01", "A02BA03", "A02BC01", "A02BX02", "A03AA07", "A05AA02", "A07DA01"],
     "Corn starch; in A02BC01 it is expected in the sugar spheres, not stated. "
     "Relevant only in high sensitivity."),
    (PART2, "Penicillin", "confirmed", "ask", ["A02BD14", "A02BD17"],
     "Contains a penicillin. The source lists this under \"not allergies, but ask\"."),
]


def load_allergens(cur) -> int:
    for _, label in CARD_PDFS:
        cur.execute("DELETE FROM atc_excipient_allergens WHERE source_document = %s", (label,))
    written = 0
    for source, allergen, confidence, action, codes, note in ALLERGEN_ROWS:
        terms = PATIENT_TERMS.get(allergen) or PATIENT_TERMS.get(allergen.split(",")[0]) or []
        if not terms:
            raise SystemExit(f"no patient terms for allergen {allergen!r} -- "
                             f"an allergen nobody can type is an allergen nobody is warned about")
        for code in codes:
            cur.execute(
                """
                INSERT INTO atc_excipient_allergens
                    (atc_code, allergen, patient_terms, confidence, action, note, source_document)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (atc_code, allergen, source_document) DO UPDATE SET
                    action = CASE
                        -- Where one PDF lists a code twice, the stronger action wins,
                        -- except that a row saying the allergen is NOT a reason to
                        -- avoid the drug is never overwritten into an alert.
                        WHEN atc_excipient_allergens.action = 'not_a_reason' THEN 'not_a_reason'
                        WHEN EXCLUDED.action = 'contraindicated' THEN 'contraindicated'
                        ELSE atc_excipient_allergens.action END,
                    note = atc_excipient_allergens.note || ' ' || EXCLUDED.note
                """,
                (code, allergen, terms, confidence, action, note, source),
            )
            written += 1
    return written


# --------------------------------------------------------------------------
# The 214 medicines ARPA does not hold
# --------------------------------------------------------------------------
AREA_HEADING = re.compile(r"^[A-Z][A-Za-z ,&'()/-]+ \(\d+\)$")
ATC_IN_TEXT = re.compile(r"\b([A-V]\d{2}[A-Z]{2}\d{2})\b")
FORM_START = re.compile(
    r"\b(Tablets?|Capsules?|Injection|Inhaler|Inhalation|Cream|Ointment|Gels?|Drops|"
    r"Eye|Syrup|Solution|Powder|Patch|Spray|Suspension|Sachet|Granules|Pessary|"
    r"Suppository|Implant|Lotion|Shampoo|Foam|Infusion|Pen|Intravitreal|Long-acting|"
    r"Cough|Delayed-release|Extended-release|Chewable|Orally|Oral|Nasal|Topical|Vial|"
    r"Depot|Sublingual|Film|Mouthwash|Enema|Nebuliser|Nebulizer|Dry|Beta-1a|ER\b)",
    re.I)


def parse_missing(filename: str) -> list[dict]:
    text = pdf_text(filename)
    text = re.sub(r"^\* Sale in India not confirmed\..*$", "", text, flags=re.M)
    text = re.sub(r"^No\. Medicine Usual form and strength ATC code$", "", text, flags=re.M)
    lines = [l.rstrip() for l in text.split("\n")]
    headings = {i: l for i, l in enumerate(lines) if AREA_HEADING.match(l)}

    entries: list[dict] = []
    current: dict | None = None
    area: str | None = None
    expected = 1
    for i, line in enumerate(lines):
        if i in headings:
            area = headings[i]
            continue
        m = re.match(r"^(\d{1,3}) (\S.*)$", line)
        if m and int(m.group(1)) == expected:
            if current:
                entries.append(current)
            current = {"list_number": expected, "therapeutic_area": area, "text": m.group(2)}
            expected += 1
        elif current and line.strip():
            current["text"] += " " + line.strip()
    if current:
        entries.append(current)

    out = []
    for e in entries:
        text_ = e["text"]
        codes = ATC_IN_TEXT.findall(text_)
        no_code = "No WHO code" in text_
        # Name is what sits before the form; the form starts at the first known
        # dosage word. An asterisk means sale in India is not confirmed.
        starred = "*" in text_.split(" ")[:3]
        body = text_.replace(" *", "", 1) if starred else text_
        # The name is what sits before the dosage form. Guessing the form from a
        # fixed word list alone left "Aflibercept Intravitreal injection 40 mg/ml"
        # as a medicine name, so a digit ends the name too: no medicine on this
        # list has one.
        form_at = FORM_START.search(body)
        digit_at = re.search(r"\d", body)
        cut = min([m.start() for m in (form_at, digit_at) if m] or [0])
        if cut:
            name = body[:cut].strip()
            form = body[cut:]
        else:
            name, form = body.strip(), None
        for code in codes:
            form = (form or "").replace(code, "").strip()
        if form:
            form = " ".join(form.replace("No WHO code", "").split()).strip(" ;,")
            # Removing the ATC codes can leave their labels behind ("1a: 1b:").
            form = re.sub(r"\b\d?[ab]?:\s*(?=$|\d?[ab]?:)", "", form).strip(" ;,:")
        out.append({
            "list_number": e["list_number"],
            "medicine_name": name,
            "therapeutic_area": re.sub(r" \(\d+\)$", "", e["therapeutic_area"] or ""),
            "usual_form_strength": form or None,
            "atc_codes": codes,
            "no_who_code": no_code,
            "india_sale_unconfirmed": starred,
        })
    return out


def load_missing(cur) -> tuple[int, int, dict[str, int]]:
    filename, label = MISSING_PDF
    cur.execute("DELETE FROM ingredient_candidates WHERE source_document = %s", (label,))
    rows = parse_missing(filename)
    written, in_who = 0, 0
    gaps: dict[str, int] = {}
    for r in rows:
        if not r["medicine_name"]:
            continue
        # Does the WHO ATC list ARPA already holds know this code?
        known = False
        if r["atc_codes"]:
            cur.execute(
                "SELECT 1 FROM who_atc_codes WHERE atc_code = ANY(%s) LIMIT 1",
                (r["atc_codes"],),
            )
            known = cur.fetchone() is not None
        in_who += 1 if known else 0

        # What ARPA already holds for this name. The PDF's "missing" means
        # missing from a spreadsheet, not from this database.
        cur.execute(
            """
            SELECT i.ingredient_id,
                   (SELECT count(*) FROM product_ingredients pi
                     WHERE pi.ingredient_id = i.ingredient_id)
            FROM ingredients i WHERE lower(i.generic_name) = lower(%s) LIMIT 1
            """,
            (r["medicine_name"],),
        )
        found = cur.fetchone()
        ing_id, products = (found[0], found[1]) if found else (None, 0)
        gap = "absent" if ing_id is None else ("ingredient_only" if products == 0
                                               else "products_exist")
        gaps[gap] = gaps.get(gap, 0) + 1

        cur.execute(
            """
            INSERT INTO ingredient_candidates
                (list_number, medicine_name, therapeutic_area, usual_form_strength,
                 atc_codes, atc_in_who_list, no_who_code, india_sale_unconfirmed,
                 strengths_verified, source_document, arpa_ingredient_id,
                 arpa_product_count, gap)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, FALSE, %s, %s, %s, %s)
            ON CONFLICT (medicine_name, source_document) DO NOTHING
            """,
            (r["list_number"], r["medicine_name"], r["therapeutic_area"],
             r["usual_form_strength"], r["atc_codes"], known, r["no_who_code"],
             r["india_sale_unconfirmed"], label, ing_id, products, gap),
        )
        written += cur.rowcount
    return written, in_who, gaps


# --------------------------------------------------------------------------
# The hepatic model's reference tables, as the PDF prints them
# --------------------------------------------------------------------------
HEPATIC_PROTEINS = [
    # (protein, gene, kind, location, phase, does_what, if_inhibited, data_source)
    ("OATP1B1", "SLCO1B1", "transporter", "basolateral", None, "takes up anions, statins, bilirubin", "drug stays in blood, bilirubin rises", "ChEMBL, vesicle"),
    ("OATP1B3", "SLCO1B3", "transporter", "basolateral", None, "takes up anions, overlaps 1B1", "same, plus altered Kp,uu", "ChEMBL, vesicle"),
    ("NTCP", "SLC10A1", "transporter", "basolateral", None, "takes up conjugated bile acids", "protective: less bile acid load", "sparse"),
    ("OCT1", "SLC22A1", "transporter", "basolateral", None, "takes up organic cations", "lower intracellular cation level", "ChEMBL, cell"),
    ("MRP3", "ABCC3", "transporter", "basolateral", None, "pumps conjugates back to blood", "loses the escape valve", "sparse"),
    ("MRP4", "ABCC4", "transporter", "basolateral", None, "pumps bile acids back to blood", "loses the escape valve", "sparse"),
    ("BSEP", "ABCB11", "transporter", "canalicular", None, "pumps bile salts into bile", "bile acids accumulate, cholestasis", "ChEMBL 2,349"),
    ("MRP2", "ABCC2", "transporter", "canalicular", None, "pumps conjugates and bilirubin", "conjugate and bilirubin retention", "ChEMBL 1,196"),
    ("BCRP", "ABCG2", "transporter", "canalicular", None, "pumps sulfates and conjugates", "conjugate retention", "ChEMBL, vesicle"),
    ("P-gp", "ABCB1", "transporter", "canalicular", None, "pumps bulky lipophilic cations", "drug accumulates inside the cell", "ChEMBL, large"),
    ("MDR3", "ABCB4", "transporter", "canalicular", None, "floppase, supplies phosphatidylcholine", "free bile salt attacks the membrane", "very sparse"),
    ("hERG", "KCNH2", "channel", "cardiac myocyte", None, "repolarising potassium current", "QT prolongation, torsades", "ChEMBL 41,078"),
    ("Nav1.5", "SCN5A", "channel", "cardiac myocyte", None, "fast sodium, depolarisation", "conduction slowing, wide QRS", "ChEMBL, patch"),
    ("Cav1.2", "CACNA1C", "channel", "cardiac myocyte", None, "L-type calcium current", "negative inotropy", "ChEMBL, patch"),
    ("MPT pore", "PPIF et al", "channel", "mitochondrion", None, "opens under calcium and oxidant load", "irreversible necrosis", "no K: state model"),
    ("Complex I", "NDUF family", "enzyme", "inner membrane", None, "first electron entry point", "ATP loss, ROS, lactic acidosis", "very sparse"),
    ("Complex III", "UQCR family", "enzyme", "inner membrane", None, "cytochrome bc1, semiquinone site", "ROS burst, ATP loss", "very sparse"),
    ("CYP3A4", "P450", "enzyme", "hepatocyte", "I", "oxidises half of all drugs", "broad bioactivation, PXR induced", "ChEMBL 57,238"),
    ("CYP2E1", "P450", "enzyme", "hepatocyte", "I", "oxidises small molecules", "high ROS leak, NAPQI route", "ChEMBL, moderate"),
    ("CYP2C9", "P450", "enzyme", "hepatocyte", "I", "oxidises acidic substrates", "narrow-index DDI", "ChEMBL 33,914"),
    ("CYP2C19", "P450", "enzyme", "hepatocyte", "I", "oxidises neutral substrates", "genotype-driven swings", "ChEMBL, moderate"),
    ("CYP1A2", "P450", "enzyme", "hepatocyte", "I", "oxidises planar aromatics", "activates nitroarenes, amines", "ChEMBL, moderate"),
    ("CYP2D6", "P450", "enzyme", "hepatocyte", "I", "oxidises basic amines", "poor metabolisers shunt flux", "ChEMBL 36,650"),
    ("FMO3", "flavin MO", "enzyme", "hepatocyte", "I", "N and S oxidation", "usually detoxifying", "sparse"),
    ("MPO", "peroxidase", "enzyme", "neutrophil", "I", "neutrophil peroxidase", "activates aromatic amines", "sparse"),
    ("UGT1A1", "transferase", "enzyme", "hepatocyte", "II", "glucuronidation", "*28 cuts capacity 65 percent", "ChEMBL, moderate"),
    ("SULT1A1", "transferase", "enzyme", "hepatocyte", "II", "sulfation", "saturates early, substrate inhibited", "sparse"),
    ("NAT2", "transferase", "enzyme", "hepatocyte", "II", "N-acetylation", "slow acetylators shunt to CYP2E1", "genotype table"),
    ("GST", "M1 / T1", "enzyme", "hepatocyte", "II", "conjugates electrophiles to GSH", "null alleles cut defence 40 pct", "genotype table"),
    ("Epoxide hydrolase", "hydrolase", "enzyme", "hepatocyte", "II", "opens reactive epoxides", "second line after GST", "sparse"),
    ("gamma-GCL", "ligase", "enzyme", "hepatocyte", "II", "rate-limiting GSH synthesis", "sets the recovery rate", "literature"),
    ("PXR", "nuclear receptor", "receptor", "hepatocyte", "regulatory", "senses xenobiotics", "induces CYP3A4, delayed DDI", "reporter assays"),
    ("CAR", "nuclear receptor", "receptor", "hepatocyte", "regulatory", "senses xenobiotics", "induces CYP2B6 and 3A4", "reporter assays"),
    ("FXR", "nuclear receptor", "receptor", "hepatocyte", "regulatory", "senses bile acids", "the cholestatic brake", "reporter assays"),
    ("PPAR-alpha", "nuclear receptor", "receptor", "hepatocyte", "regulatory", "controls fatty acid oxidation", "blockade gives steatosis", "reporter assays"),
    ("Nrf2 / KEAP1", "nuclear receptor", "receptor", "hepatocyte", "regulatory", "senses electrophiles", "the adaptation response", "reporter assays"),
    ("TNFR1 / Fas", "death receptor", "receptor", "hepatocyte", "execution", "receives cytokine death signal", "cFLIP decides live or die", "no K needed"),
    ("TLR4", "pattern receptor", "receptor", "hepatocyte", "execution", "senses HMGB1 from dead cells", "amplifies the injury loop", "no K needed"),
    ("HLA class I / II", "MHC", "receptor", "immune", "execution", "presents drug-modified peptide", "idiosyncratic DILI, allele specific", "allele table"),
]

HEPATIC_GATES = [
    ("G0", "Identity", "Delivery", "no split", "descriptor vector from structure", "cannot parse: hard stop"),
    ("G1", "Dissolution", "Delivery", "dissolved / solid", "Do = (D / 250 mL) / S_pH ; F = min(1, 1/Do)", "F below 0.3"),
    ("G2", "Gut wall", "Delivery", "gut-lost / portal", "Fg = 1 / (1 + CLint,gut / Qgut)", "Fg below 0.5"),
    ("G3", "Hepatic inlet", "Delivery", "no split", "Cin = Csys + Fa Fg ka D / (Qh MW)", "sets the driving level"),
    ("G4", "Uptake", "Uptake and partition", "taken up / passes by", "Kp,uu = (CLupt + PS) / (CLeff + PS + CLmet)", "Kp,uu above 10"),
    ("G5", "Partition", "Uptake and partition", "cytosol / lyso / mito", "psi_lys ; Cmito/Ccyt = exp(-zF dpsi / RT)", "mito above 50x"),
    ("G6", "Phase I", "Transformation", "stable / reactive", "Jbio = CLint C SUM ak wk SUM fm,j wj,k Xi_k", "Jbio / Jref above 1"),
    ("G7", "Reactive disposal", "Transformation", "conjugated / bound / cycling", "M = log10( Ccap / Jbio )", "M below 1"),
    ("G8", "Conjugation", "Transformation", "glucuronide / sulfate / acetyl", "cofactor ODE ; SULT substrate inhibition", "pool down over 50 pct"),
    ("G9", "Canalicular efflux", "Clearance", "bile / retained", "AF = Jin / (Jin - (1-I_BSEP) v - SUM (1-I_Y) vY)", "AF above 3"),
    ("G10", "Basolateral escape", "Clearance", "to blood / accumulated", "relief flux via MRP3 and MRP4", "escape below 0.2"),
    ("G11", "Mitochondria", "Damage and response", "no split", "J_ETC ; U ; P_MPT logistic in Ca, GSH, H2O2", "phi above phi star"),
    ("G12", "Organelle stress", "Damage and response", "no split", "beta-oxidation block ; phospholipid load", "per-pathway threshold"),
    ("G13", "Death execution", "Damage and response", "survive / apoptosis / necrosis", "f_nec = k_nec / (k_nec + k_apo)", "f_nec above 0.3"),
    ("G14", "Immune", "Damage and response", "tolerised / activated", "rho_adduct to Pi_A to P_act ; LR by allele", "above allele prior"),
    ("G15", "Adaptation", "Damage and response", "no split", "d/dt ( Ccap / Jbio ) under Nrf2, PXR, CAR", "derivative negative"),
    ("G16", "Systemic", "Verdict", "no split", "bilirubin clearance ; hERG margin ; eGFR", "per-organ threshold"),
    ("G17", "Verdict", "Verdict", "no split", "H = 1 - PROD (1 - Lambda_r) ; R value ; Weibull", "assembles the trace"),
]


def load_hepatic_model(cur) -> tuple[int, int]:
    _, label = LIVER_PDF
    cur.execute("DELETE FROM hepatic_model_proteins WHERE source_document = %s", (label,))
    cur.execute("DELETE FROM hepatic_model_gates WHERE source_document = %s", (label,))
    for row in HEPATIC_PROTEINS:
        cur.execute(
            """
            INSERT INTO hepatic_model_proteins
                (protein, gene, kind, location, phase, does_what, if_inhibited,
                 data_source, source_document)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (protein, source_document) DO NOTHING
            """,
            (*row, label),
        )
    for row in HEPATIC_GATES:
        cur.execute(
            """
            INSERT INTO hepatic_model_gates
                (gate_code, gate_name, stage, splits_into, formula, flags_when, source_document)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (gate_code) DO UPDATE SET
                gate_name = EXCLUDED.gate_name, stage = EXCLUDED.stage,
                splits_into = EXCLUDED.splits_into, formula = EXCLUDED.formula,
                flags_when = EXCLUDED.flags_when
            """,
            (*row, label),
        )
    return len(HEPATIC_PROTEINS), len(HEPATIC_GATES)


# --------------------------------------------------------------------------
def main() -> int:
    dry_run = "--dry-run" in sys.argv

    missing = [f for f, _ in CARD_PDFS] + [MISSING_PDF[0], LIVER_PDF[0]]
    absent = [f for f in missing if not os.path.isfile(os.path.join(PDF_DIR, f))]
    if absent:
        print(f"PDFs not found in {PDF_DIR}:", file=sys.stderr)
        for f in absent:
            print(f"  {f}", file=sys.stderr)
        return 1

    with psycopg.connect(config.DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cards, thin = load_cards(cur)
            allergens = load_allergens(cur)
            candidates, in_who, gaps = load_missing(cur)
            proteins, gates = load_hepatic_model(cur)
            if dry_run:
                conn.rollback()
            else:
                conn.commit()

    print("WOULD WRITE (dry run):" if dry_run else "WROTE:")
    print(f"  ATC drug cards        {cards}"
          + (f"  ({thin} thin cards skipped)" if thin else ""))
    print(f"  excipient allergens   {allergens} code-allergen rows")
    print(f"  ingredient candidates {candidates}  ({in_who} whose ATC code is in ARPA's WHO list)")
    print(f"      already have products in ARPA: {gaps.get('products_exist', 0)}; "
          f"ingredient but no product: {gaps.get('ingredient_only', 0)}; "
          f"not in ARPA at all: {gaps.get('absent', 0)}")
    print(f"  hepatic model         {proteins} proteins, {gates} gates")
    print()
    print("  The cards and the hepatic model fire nothing: they are reference text.")
    print("  Nothing here is clinician reviewed (reviewed_by is NULL on every row).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
