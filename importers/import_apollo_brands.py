"""Load Apollo brands into ARPA's database, with their exact ingredients and strength.

    .venv/bin/python importers/import_apollo_brands.py --dry-run   # counts and report only
    .venv/bin/python importers/import_apollo_brands.py             # write to the database

Why: the main page (static/index.html) and the audit find medicines in
drug_products / product_ingredients. Putting the Apollo brands there makes the
main page search, the Medicine Predictor and every clinical check (DDI, ADR,
organ, PK/PD, QT, pregnancy, renal) work on them with no change to the page.

What goes in, per Apollo brand (apollo_atc.Catalogue.ingredients):
  * strength from the xlsx when it has the exact formulation, else from Apollo,
    stored exactly as written ('15 mg/5 ml', '0.5% w/v'); the basis column says
    which list it came from.
  * every ingredient must already be an ARPA ingredient (the clinical tables are
    keyed on those). A brand with ANY ingredient ARPA does not know is NOT loaded
    (decided 17 Dec 2026): a half-loaded brand would be audited without that salt.

Never loaded, and listed in the skip report with the reason:
  no ingredients in Apollo, a strength that cannot be read, an ingredient not in
  ARPA, or a brand already in the database with the same name and ingredients.

Re-runnable: every Apollo row has a product_id starting 'APL', and those rows are
replaced as a whole inside one transaction. Nothing else in the database changes.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from apollo_atc import get_catalogue, ingredient_key, name_tokens, plain_name  # noqa: E402

ID_PREFIX = "APL"

# Words that describe the form or the unit, not the brand. Two names that differ
# only in these ('Cilniron 5 mg oral tablet' / 'Cilniron 5mg Tablet') are one brand.
_NOISE = {
    "mg", "mcg", "g", "gm", "ml", "iu", "w", "v", "tablet", "tablets", "tab", "capsule", "capsules",
    "cap", "oral", "injection", "inj", "syrup", "suspension", "drops", "drop", "eye", "ear", "nasal",
    "cream", "gel", "ointment", "lotion", "solution", "powder", "for", "film", "coated", "spray",
    "infusion", "vial", "dispersible", "s", "strip", "of", "per", "and", "cutaneous", "sr", "er",
}

# Dosage-form words read from the brand name when Apollo leaves the form blank.
# The form decides topical vs systemic in the audit, so a blank form must not
# make a cream count as a tablet.
_FORM_FROM_NAME = (
    ("eye drop", "Eye Drops"), ("ear drop", "Ear Drops"), ("nasal spray", "Nasal Spray"),
    ("eye ointment", "Eye Ointment"), ("injection", "Injection"), ("infusion", "Infusion"),
    ("cream", "Cream"), ("ointment", "Ointment"), ("gel", "Gel"), ("lotion", "Lotion"),
    ("shampoo", "Shampoo"), ("soap", "Soap"), ("inhaler", "Inhaler"), ("rotacap", "Rotacap"),
    ("respule", "Respules"), ("syrup", "Syrup"), ("suspension", "Suspension"), ("drops", "Drops"),
    ("capsule", "Capsule"), ("tablet", "Tablet"), ("sachet", "Sachet"), ("powder", "Powder"),
)


def brand_key(name: str) -> tuple[str, ...]:
    return tuple(t for t in name_tokens(name) if t not in _NOISE)


def dosage_form_for(form: str, name: str) -> str | None:
    if form and form.strip().lower() not in ("", "india"):
        return form.strip()
    low = f" {name.lower()} "
    for word, label in _FORM_FROM_NAME:
        if word in low:
            return label
    return None


_UNIT_SPLIT = re.compile(r"^\s*([\d.]+)\s*(.*)$")


def strength_parts(item: dict) -> tuple[float, str] | None:
    """'15 mg/5 ml' -> (15.0, 'mg/5 ml'); '0.5% w/v' -> (0.5, '% w/v')."""
    text = item.get("text")
    if not text or item.get("amount") is None:
        return None
    m = _UNIT_SPLIT.match(text)
    if not m:
        return None
    value, unit = float(m.group(1)), m.group(2).strip()
    if value <= 0 or not unit or value >= 1e8:
        return None
    return value, unit


# Words that make a salt-stripped name a bare inorganic fragment, not a molecule:
# 'disodium hydrogen citrate' and 'disodium hydrogen phosphate' both strip to
# 'disodium hydrogen' and are different medicines.
_INORGANIC = {"disodium", "dipotassium", "trisodium", "hydrogen", "sodium", "potassium", "calcium",
              "magnesium", "zinc", "ferrous", "ferric", "aluminium", "aluminum", "ammonium", "lithium"}


def key_usable(key: str) -> bool:
    """A salt-stripped key may link two names only when it is a real molecule name:
    4+ letters ('l-lysine' and 'l-arginine' both strip to 'l') and not only
    inorganic words."""
    words = key.split()
    return len(key.replace(" ", "")) >= 4 and not all(w in _INORGANIC for w in words) \
        and "hydrogen" not in words


def load_arpa_ingredients(cur: psycopg.Cursor) -> tuple[dict[str, str], dict[str, str]]:
    """Two lookups to ARPA ingredient_id: by exact plain name (salt kept) and by
    moiety key (salt stripped). Exact name is tried first. When several ARPA
    ingredients share a key, the one named exactly the key wins ('epinephrine' over
    'epinephrine bitartrate'), then one with an ATC code, then the lowest id, so
    the choice is the same on every run."""
    cur.execute("SELECT ingredient_id, generic_name::text, preferred_name::text, atc_code FROM ingredients")
    by_plain: dict[str, list[tuple]] = defaultdict(list)
    by_key: dict[str, list[tuple]] = defaultdict(list)
    for iid, gname, pname, atc in cur.fetchall():
        for n in {gname, pname}:
            if not n:
                continue
            pn, k = plain_name(n), ingredient_key(n)
            by_plain[pn].append(((0 if atc else 1, iid), iid))
            if key_usable(k):
                by_key[k].append(((0 if pn == k else 1, 0 if atc else 1, iid), iid))
    pick = lambda d: {k: min(v)[1] for k, v in d.items() if k}  # noqa: E731
    return pick(by_plain), pick(by_key)


def arpa_ingredient_id(item: dict, by_plain: dict, by_key: dict) -> str | None:
    names = [item.get("apollo_name"), item.get("name"), item.get("standard_name")]
    for n in names:
        if n and plain_name(n) in by_plain:
            return by_plain[plain_name(n)]
    for n in names:
        k = ingredient_key(n) if n else ""
        if k and key_usable(k) and k in by_key:
            return by_key[k]
    return None


def existing_brand_keys(cur: psycopg.Cursor) -> set[tuple]:
    """(brand words, ingredient ids) of every non-Apollo product already loaded."""
    cur.execute("""
        SELECT p.brand_name::text, array_agg(DISTINCT pi.ingredient_id)
        FROM drug_products p JOIN product_ingredients pi USING (product_id)
        WHERE p.product_id NOT LIKE %s
        GROUP BY p.product_id, p.brand_name
    """, (ID_PREFIX + "%",))
    return {(brand_key(name), frozenset(ids)) for name, ids in cur.fetchall()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="count and write the report, change nothing")
    ap.add_argument("--report", default=str(Path(config.APOLLO_CSV).with_name("apollo_import_skipped.csv")))
    args = ap.parse_args()

    cat = get_catalogue()
    reasons: Counter = Counter()
    missing_ing: Counter = Counter()
    products: list[tuple] = []
    links: list[tuple] = []
    skipped: list[tuple] = []
    src_count: Counter = Counter()

    with psycopg.connect(config.DATABASE_URL) as conn:
        with conn.cursor() as cur:
            by_plain, by_key = load_arpa_ingredients(cur)
            already = existing_brand_keys(cur)

        seen: set[tuple] = set()
        for pid, p in cat.products.items():
            ing = cat.ingredients(pid)
            if ing["source"] == "none":
                reasons["no ingredients in Apollo"] += 1
                skipped.append((p.drug_name, p.active_ingredient, "no ingredients in Apollo", ""))
                continue
            rows, problem, detail = [], None, ""
            for item in ing["items"]:
                sp = strength_parts(item)
                if sp is None:
                    problem, detail = "strength could not be read", item.get("apollo_name") or ""
                    break
                iid = arpa_ingredient_id(item, by_plain, by_key)
                if iid is None:
                    problem, detail = "ingredient not in ARPA", item.get("apollo_name") or ""
                    missing_ing[plain_name(detail)] += 1
                    break
                basis = "ARPA xlsx" if ing["source"] == "xlsx" else "Apollo list"
                rows.append((iid, sp[0], sp[1], basis))
            if problem:
                reasons[problem] += 1
                skipped.append((p.drug_name, p.active_ingredient, problem, detail))
                continue
            key = (brand_key(p.drug_name), frozenset(r[0] for r in rows))
            if key in already:
                reasons["already in the database (same name, same ingredients)"] += 1
                continue
            # The same Apollo product listed twice under trivially different names.
            dedup = (key, tuple(sorted((r[0], r[1], r[2]) for r in rows)))
            if dedup in seen:
                reasons["duplicate Apollo row"] += 1
                continue
            seen.add(dedup)
            new_id = ID_PREFIX + pid.removeprefix("ap_").upper()
            products.append((new_id, p.drug_name, dosage_form_for(p.dosage_form, p.drug_name)))
            # One row per (ingredient, strength, unit, basis): the table's key.
            for r in {(iid, v, u, b) for iid, v, u, b in rows}:
                links.append((new_id, *r))
            src_count[ing["source"]] += 1

    total = len(cat.products)
    print(f"Apollo products:        {total:>8,}")
    print(f"To load:                {len(products):>8,}  (strength from xlsx: {src_count['xlsx']:,}, "
          f"from Apollo: {src_count['apollo']:,})")
    print(f"Ingredient rows:        {len(links):>8,}")
    print("Not loaded:")
    for r, n in reasons.most_common():
        print(f"  {n:>8,}  {r}")
    print("Ingredients most often missing from ARPA (brands with them are NOT loaded):")
    for n, c in missing_ing.most_common(15):
        print(f"  {c:>8,}  {n}")

    report = Path(args.report)
    with report.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["drug_name", "active_ingredient", "reason", "detail"])
        w.writerows(skipped)
    print(f"Skip report: {report}")

    if args.dry_run:
        print("Dry run: the database was not changed.")
        return 0

    with psycopg.connect(config.DATABASE_URL) as conn:
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("DELETE FROM drug_products WHERE product_id LIKE %s", (ID_PREFIX + "%",))
            removed = cur.rowcount
            with cur.copy("COPY drug_products (product_id, brand_name, dosage_form, market_status) FROM STDIN") as cp:
                for pid, name, form in products:
                    cp.write_row((pid, name, form, "Active"))
            with cur.copy("COPY product_ingredients (product_id, ingredient_id, strength_value, strength_unit, basis, is_active) FROM STDIN") as cp:
                for row in links:
                    cp.write_row((*row, True))
    print(f"Loaded {len(products):,} Apollo brands ({removed:,} earlier Apollo rows replaced).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
