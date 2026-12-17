"""Map every Apollo brand to its exact ingredients and strength (from the xlsx
when an exact formulation exists, else from Apollo) and to WHO ATC codes.

    .venv/bin/python scripts/map_apollo_to_atc.py [--out path.csv]

Output columns: product_id, drug_name, active_ingredient, dosage_form, route,
status, atc_codes, needs_doctor_choice, options, missing_ingredients, message.

status is one of
  MATCHED          every ingredient has exactly one ATC code
  NEEDS_SELECTION  an ingredient has more than one fitting code: the doctor picks
  PARTIAL          an ingredient has no ATC code (named in missing_ingredients)
  NO_INGREDIENTS   Apollo lists no ingredient for the brand

The script also prints a summary and the ingredients most often missing, which
is the to-do list for INGREDIENT_SYNONYMS in apollo_atc.py.
"""
import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from apollo_atc import get_catalogue  # noqa: E402
import config  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(config.APOLLO_CSV).with_name("apollo_atc_mapping.csv")))
    ap.add_argument("--top-missing", type=int, default=40)
    args = ap.parse_args()

    cat = get_catalogue()
    status_count: Counter = Counter()
    missing_count: Counter = Counter()
    choose_count: Counter = Counter()
    who_count: Counter = Counter()
    source_count: Counter = Counter()
    products_using_who = 0
    if cat.fallback_error:
        print(f"WARNING: WHO ATC fallback is OFF: {cat.fallback_error}\n")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["product_id", "drug_name", "active_ingredient", "dosage_form",
                    "ingredient_source", "xlsx_formulation", "ingredients_with_strength", "route", "status",
                    "atc_codes", "needs_doctor_choice", "options", "missing_ingredients",
                    "who_fallback_ingredients", "message"])
        for pid, p in cat.products.items():
            r = cat.resolve(pid)
            ing = cat.ingredients(pid)
            source_count[ing["source"]] += 1
            status_count[r["status"]] += 1
            missing = [c["ingredient"] for c in r["components"] if c["status"] in ("NOT_IN_ATC_SHEET", "NO_ATC")]
            choose = [c for c in r["components"] if c["status"] == "CHOOSE"]
            for m in missing:
                missing_count[m] += 1
            for c in choose:
                choose_count[c["ingredient"]] += 1
            who = [c["ingredient"] for c in r["components"]
                   if c.get("source") == "who_atc" and c["status"] in ("MATCHED", "CHOOSE")]
            for i in who:
                who_count[i] += 1
            products_using_who += bool(who)
            options = "; ".join(
                f'{c["ingredient"]}: ' + " | ".join(o["atc"] for o in c["options"]) for c in choose)
            w.writerow([pid, p.drug_name, p.active_ingredient, p.dosage_form,
                        ing["source"], ing.get("formulation") or "",
                        " + ".join(f'{x["name"]} {x["text"] or "(strength not given)"}' for x in ing["items"]),
                        r["route"] or "",
                        r["status"], "+".join(r["atc_codes"]), "yes" if choose else "no",
                        options, ", ".join(missing), ", ".join(who), r["message"]])

    total = sum(status_count.values())
    print(f"Wrote {out}  ({total:,} distinct Apollo products)\n")
    print("Ingredients and strength:")
    for src, label in (("xlsx", "exact formulation in the xlsx"), ("apollo", "Apollo values (no exact xlsx formulation)"),
                       ("none", "no ingredients listed")):
        n = source_count.get(src, 0)
        print(f"  {label:<44} {n:>8,}  {100 * n / max(total, 1):5.1f}%")
    print("\nATC codes (kept in the API, not shown on the page):")
    for s in ("MATCHED", "NEEDS_SELECTION", "PARTIAL", "NO_INGREDIENTS"):
        n = status_count.get(s, 0)
        print(f"  {s:<16} {n:>8,}  {100 * n / max(total, 1):5.1f}%")
    print(f"\n  Products using at least one WHO-list code: {products_using_who:,}")
    print("  Top WHO-list ingredients: " + ", ".join(f"{k} ({v:,})" for k, v in who_count.most_common(8)))
    print(f"\nIngredients most often without an ATC code (top {args.top_missing}):")
    for name, n in missing_count.most_common(args.top_missing):
        print(f"  {n:>6,}  {name}")
    print("\nIngredients most often needing the doctor's choice (top 15):")
    for name, n in choose_count.most_common(15):
        print(f"  {n:>6,}  {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
