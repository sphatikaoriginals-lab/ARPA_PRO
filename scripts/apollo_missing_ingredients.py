"""Worklist for Apollo products whose ingredient field is empty. Loads NOTHING.

Writes data_sources/apollo/apollo_missing_ingredients.csv: the products that
look like medicines, each with a SUGGESTED composition taken from other
products of the same brand family. A suggestion is a lead for a pharmacist to
check on the pack, not data: brand families often change salt between variants.

    .venv/bin/python scripts/apollo_missing_ingredients.py
"""
import csv
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402

DRUG_FORM = re.compile(r"\b(tablets?|tab|capsules?|cap|injection|inj|syrup|suspension|ointment|inhaler|rotacaps?|respules?|infusion|eye drops?|ear drops?)\b", re.I)
STRENGTH = re.compile(r"\d\s?(mg|mcg|iu)\b|\b\d+(\.\d+)?\s?%", re.I)
SUPPLEMENT = re.compile(r"\b(vitamin|protein|collagen|biotin|omega|fish oil|herbal|ayurved\w*|gummies|candy|wellness|nutrition|shampoo|soap|serum|face|hair|skin|himalaya|dabur|patanjali)\b", re.I)


def salts(composition: str) -> frozenset:
    """Salt names only, strengths removed, so two variants can be compared."""
    out = set()
    for part in composition.split("+"):
        name = re.sub(r"-?\s*[\d.]+.*$", "", part).strip(" -").lower()
        if name and name not in ("mg", "mcg", "g", "ml", "iu", "w/w", "w/v"):
            out.add(name)
    return frozenset(out)


def family(name: str) -> str:
    first = name.split()[0].lower() if name.split() else ""
    return first if len(first) >= 4 and first.isalpha() else ""


def main() -> int:
    with open(config.APOLLO_CSV, encoding="utf-8-sig", errors="replace") as fh:
        next(fh)  # title line
        rows = list(csv.DictReader(fh))

    known = defaultdict(Counter)
    empty = {}
    for r in rows:
        name, comp = (r["drug_name"] or "").strip(), (r["active_ingredient"] or "").strip()
        if comp:
            if family(name):
                known[family(name)][salts(comp)] += 1
        else:
            empty[name] = r

    medicine_like = [n for n in empty if DRUG_FORM.search(n) and STRENGTH.search(n) and not SUPPLEMENT.search(n)]
    out = Path(config.APOLLO_CSV).with_name("apollo_missing_ingredients.csv")
    suggested = 0
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["drug_name", "suggested_salts_UNVERIFIED", "based_on_products", "verified_composition"])
        for n in sorted(medicine_like):
            seen = known.get(family(n))
            # suggest only when every other product of the family has the same salts
            if seen and len(seen) == 1:
                (combo, count), = seen.items()
                w.writerow([n, "+".join(sorted(combo)), count, ""])
                suggested += 1
            else:
                w.writerow([n, "", "", ""])
    print(f"products with no ingredients:      {len(empty):,}")
    print(f"  look like a medicine:            {len(medicine_like):,}")
    print(f"    with an unverified suggestion: {suggested:,}")
    print(f"  supplements, devices, cosmetics or unclear: {len(empty) - len(medicine_like):,}")
    print(f"worklist: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
