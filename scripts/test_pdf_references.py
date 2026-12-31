#!/usr/bin/env python3
"""Checks on the data read out of the six reference PDFs.

    .venv/bin/python scripts/test_pdf_references.py

Run after changing importers/import_atc_pdf_references.py or the excipient
allergy path in app.py.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg

import app
import config

PASS, FAIL = 0, 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  \033[32mPASS\033[0m {name}")
    else:
        FAIL += 1
        print(f"  \033[31mFAIL\033[0m {name}  {detail}")


def one(cur, sql, params=()):
    cur.execute(sql, params)
    row = cur.fetchone()
    return row[0] if row else None


def main() -> int:
    with psycopg.connect(config.DATABASE_URL) as conn, conn.cursor() as cur:
        print("\nRow counts")
        check("479 drug cards loaded (389 + 53 + 37)",
              one(cur, "SELECT count(*) FROM atc_safety_cards") == 479,
              str(one(cur, "SELECT count(*) FROM atc_safety_cards")))
        check("380 unique ATC codes across the cards",
              one(cur, "SELECT count(DISTINCT atc_code) FROM atc_safety_cards") == 380)
        check("214 candidate medicines",
              one(cur, "SELECT count(*) FROM ingredient_candidates") == 214)
        check("39 hepatic model proteins",
              one(cur, "SELECT count(*) FROM hepatic_model_proteins") == 39)
        check("18 hepatic gates, G0 to G17",
              one(cur, "SELECT count(*) FROM hepatic_model_gates") == 18)
        check("137 code-allergen rows",
              one(cur, "SELECT count(*) FROM atc_excipient_allergens") == 137)

        print("\nThe injection cards that the first key silently dropped")
        for code, name in [("A04AD12", "Fosaprepitant injection (IV; turns into aprepitant)"),
                           ("A02BA03", "Famotidine injection (IV)"),
                           ("A03AA07", "Dicycloverine injection (IM only)")]:
            check(f"{code} keeps its injection card",
                  one(cur, "SELECT count(*) FROM atc_safety_cards WHERE atc_code = %s"
                           " AND drug_name = %s", (code, name)) == 1)

        print("\nCards are whole, not half-parsed")
        check("every card has at least 4 filled fields",
              one(cur, """
                  SELECT count(*) FROM atc_safety_cards WHERE
                    (ingredients_text IS NOT NULL)::int + (adrs IS NOT NULL)::int
                  + (ddi_text IS NOT NULL)::int + (pk_pd IS NOT NULL)::int
                  + (organ_toxicity IS NOT NULL)::int + (food_allergy IS NOT NULL)::int < 4
              """) == 0)
        check("DDI text did not land inside the ADR field",
              one(cur, "SELECT count(*) FROM atc_safety_cards"
                       " WHERE POSITION('Drug interactions (DDI)' IN adrs) > 0") == 0,
              "the (DDI) label needs a lookahead, not a word boundary")
        check("cimetidine's DDI text is in ddi_text",
              "warfarin" in (one(cur, "SELECT ddi_text FROM atc_safety_cards"
                                      " WHERE atc_code = 'A02BA01' LIMIT 1") or "").lower())

        print("\nNothing here claims a review it has not had")
        for table in ("atc_safety_cards", "atc_excipient_allergens", "ingredient_candidates"):
            check(f"{table}: reviewed_by is NULL on every row",
                  one(cur, f"SELECT count(*) FROM {table} WHERE reviewed_by IS NOT NULL") == 0)
        check("no candidate is marked strength-verified",
              one(cur, "SELECT count(*) FROM ingredient_candidates WHERE strengths_verified") == 0)

        print("\nThe 214 are a worklist, not prescribable names")
        # The PDF's "missing" means missing from a spreadsheet, not from this
        # database: 205 of the 214 are already here. What matters is that the
        # importer added none of them, so nothing became newly prescribable with
        # no safety data behind it.
        check("the importer created no ingredient of its own",
              one(cur, """
                  SELECT count(*) FROM ingredient_candidates c
                  JOIN ingredients i ON i.ingredient_id = c.arpa_ingredient_id
                  WHERE i.created_at > c.created_at
              """) == 0,
              "a name that resolves with no safety data reads as 'no rule matched', "
              "which looks like safe")
        check("each candidate says what ARPA already holds for it",
              one(cur, "SELECT count(*) FROM ingredient_candidates WHERE gap IS NULL") == 0)
        check("9 of the 214 are genuinely absent from ARPA",
              one(cur, "SELECT count(*) FROM ingredient_candidates WHERE gap = 'absent'") == 9,
              str(one(cur, "SELECT count(*) FROM ingredient_candidates WHERE gap = 'absent'")))
        check("no candidate name carries its dosage form or a strength",
              one(cur, "SELECT count(*) FROM ingredient_candidates"
                       " WHERE medicine_name ~ '[0-9]'") == 0,
              "the name/form split fell back to the first digit for a reason")
        check("211 candidates carry a code ARPA's WHO list knows",
              one(cur, "SELECT count(*) FROM ingredient_candidates WHERE atc_in_who_list") == 211)
        check("every candidate has a code or says there is none",
              one(cur, "SELECT count(*) FROM ingredient_candidates"
                       " WHERE cardinality(atc_codes) = 0 AND NOT no_who_code") == 0)
        check("14 are flagged as not confirmed for sale in India",
              one(cur, "SELECT count(*) FROM ingredient_candidates"
                       " WHERE india_sale_unconfirmed") == 14,
              str(one(cur, "SELECT count(*) FROM ingredient_candidates"
                           " WHERE india_sale_unconfirmed")))

        print("\nExcipient allergens fire, and fire the right way")
        check("the shellfish row is stored as 'not a reason', never an alert",
              one(cur, "SELECT action FROM atc_excipient_allergens"
                       " WHERE allergen = 'Shellfish'") == "not_a_reason")
        check("arachis oil enema is contraindicated for peanut",
              one(cur, "SELECT action FROM atc_excipient_allergens WHERE atc_code = 'A06AG06'"
                       " AND allergen = 'Peanut' ORDER BY action LIMIT 1") == "contraindicated")
        check("penicillin rows follow the source and only say 'ask'",
              one(cur, "SELECT count(*) FROM atc_excipient_allergens"
                       " WHERE allergen = 'Penicillin' AND action = 'contraindicated'") == 0,
              "the PDFs list penicillin under 'not a food allergy, but ask'")
        check("every allergen row has terms a patient could actually say",
              one(cur, "SELECT count(*) FROM atc_excipient_allergens"
                       " WHERE cardinality(patient_terms) = 0") == 0)

        print("\nThe audit path")
        alerts, reassurances, understood = app._excipient_allergen_alerts(
            cur,
            {"ING_X": {"ingredient_id": "ING_X", "generic_name": "Dronabinol",
                       "primary_atc": "A04AD10", "brands": []}},
            ["sesame"],
        )
        check("sesame against dronabinol is Contraindicated",
              len(alerts) == 1 and alerts[0]["severity"] == "Contraindicated",
              str(alerts))
        check("the alert tells the prescriber to check the pack",
              bool(alerts) and "check the pack in hand" in alerts[0]["clinical_management"])
        check("the term counts as understood, so it leaves unmatched_terms",
              understood == {"sesame"}, str(understood))

        alerts, reassurances, understood = app._excipient_allergen_alerts(
            cur,
            {"ING_Y": {"ingredient_id": "ING_Y", "generic_name": "Tibezonium iodide",
                       "primary_atc": "A01AB15", "brands": []}},
            ["shellfish"],
        )
        check("shellfish raises no alert at all",
              alerts == [], str(alerts))
        check("shellfish comes back as a reassurance instead",
              len(reassurances) == 1
              and "not a reason to avoid" in reassurances[0]["clinical_management"])

        # Two PDFs cover A04AD10, so the same finding must not be shown twice.
        alerts, _, _ = app._excipient_allergen_alerts(
            cur,
            {"ING_X": {"ingredient_id": "ING_X", "generic_name": "Dronabinol",
                       "primary_atc": "A04AD10", "brands": []}},
            ["sesame", "soy"],
        )
        by_pair = [(a["generic_name"], a["allergy_class"]) for a in alerts]
        check("overlapping PDFs do not produce a duplicate alert",
              len(by_pair) == len(set(by_pair)), str(by_pair))

        print("\nThe reference tables fire nothing")
        check("atc_safety_cards is not in the clinical check list",
              "atc_safety_cards" not in dict(app.CLINICAL_CHECK_TABLES),
              "a card must never drive a severity")
        check("the allergen table IS in the clinical check list",
              "atc_excipient_allergens" in dict(app.CLINICAL_CHECK_TABLES),
              "a missing allergen table has to show up in checks_skipped")
        check("BSEP is recorded with its gene and what blocking it does",
              (one(cur, "SELECT if_inhibited FROM hepatic_model_proteins"
                        " WHERE protein = 'BSEP'") or "").startswith("bile acids accumulate"))
        check("G7 is recorded as the load-bearing gate's margin formula",
              "Ccap / Jbio" in (one(cur, "SELECT formula FROM hepatic_model_gates"
                                        " WHERE gate_code = 'G7'") or ""))

    print(f"\n  {PASS} passed, {FAIL} failed\n")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
