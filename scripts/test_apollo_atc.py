"""Regression tests for the Apollo brand -> ATC mapper (apollo_atc.py).

    .venv/bin/python scripts/test_apollo_atc.py

Uses the real data files (data_sources/apollo/). A brand that is missing from
the data is a FAILURE, not a pass: a check that did not run has verified nothing.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from apollo_atc import get_catalogue, parse_ingredients, plain_name  # noqa: E402

GRN, RED, DIM, RST = "\033[32m", "\033[31m", "\033[2m", "\033[0m"
res = {"pass": 0, "fail": 0}


def check(name, cond, detail=""):
    res["pass" if cond else "fail"] += 1
    print(f"  {GRN}PASS{RST} {name}" if cond else f"  {RED}FAIL{RST} {name}  {DIM}{detail}{RST}")


def first(cat, query, name_contains=None):
    r = cat.search_brand(query, limit=25)
    for c in r["choices"]:
        if name_contains is None or name_contains.lower() in c["drug_name"].lower():
            return r, c
    return r, None


print("Parsing")
check("two salts with strengths",
      parse_ingredients("LEVOCETIRIZINE+ MONTELUKAST-2.5+ 4MG+ MG") == [("LEVOCETIRIZINE", 2.5), ("MONTELUKAST", 4.0)])
check("hyphen inside a name is kept", parse_ingredients("N-ACETYLCYSTEINE-600MG") == [("N-ACETYLCYSTEINE", 600.0)])
check("no strength", parse_ingredients("CURCUMA LONGA-") == [("CURCUMA LONGA", None)])
check("blank", parse_ingredients("") == [])
check("strength count mismatch is not guessed",
      parse_ingredients("A+ B-5MG") == [("A", None), ("B", None)])
check("Indian spelling", plain_name("AMOXYCILLIN") == "amoxicillin")

cat = get_catalogue()

print("\nBrand -> ATC")
cases = [
    # query, name must contain, expected status, expected codes
    ("Telma 40", "Telma 40 mg Tablet", "MATCHED", ["C09CA07"]),
    ("Pan 40", "PAN 40 Tablet", "MATCHED", ["A02BC02"]),
    ("Augmentin 625 Duo", "Augmentin 625 Duo", "MATCHED", ["J01CR02"]),        # WHO combination code
    ("Montair LC Kid", "Montair LC Kid Tablet", "MATCHED", ["R06AE09", "R03DC03"]),  # one code per salt
    ("Moxrest", "Moxrest Eye Drops", "MATCHED", ["S01AE07"]),                  # eye route, not J01
    ("Ecosprin 75", "Ecosprin 75 Tablet", "MATCHED", ["B01AC06"]),             # low dose: antiplatelet
    ("Dolo 650", "Dolo-650", "MATCHED", ["N02BE01"]),
]
for q, name, status, codes in cases:
    r, c = first(cat, q, name)
    if c is None:
        check(f"{q}: found in Apollo", False, f"no choice containing {name!r}: {r['message']}")
        continue
    a = c["atc"]
    check(f"{q} -> {codes}", a["status"] == status and a["atc_codes"] == codes,
          f"got {a['status']} {a['atc_codes']}")

print("\nSafety")
r = cat.search_brand("Telma 40")
check("search always needs confirmation", r["needs_confirmation"] is True)
check("several Telma 40 products -> doctor chooses", r["status"] == "choose" and len(r["choices"]) > 1)

r, c = first(cat, "Augmentn 625")
check("misspelling found but marked as close spelling",
      c is not None and c["match"] == "spelling_corrected", r["message"])

r = cat.search_brand("Ecosprin 9999")
check("unknown strength: brand family shown, marked strength_not_found",
      r["choices"] and all(c["match"] == "strength_not_found" for c in r["choices"]), r["message"])

r = cat.search_brand("Zqxvbrandnotreal")
check("nonsense name -> not_found", r["status"] == "not_found" and not r["choices"])

# An oral product whose ingredient the sheet has only as an eye drop must not be
# offered the eye code.
pid = next((pid for pid, p in cat.products.items()
            if p.active_ingredient.upper().startswith("PHENYLEPHRINE-")
            and "tablet" in p.dosage_form.lower()), None)
if pid is None:
    check("oral phenylephrine present in data", False)
else:
    comp = cat.resolve(pid)["components"][0]
    check("oral phenylephrine is not given an eye (S01) code",
          comp["status"] == "NO_ATC" and comp["atc"] is None and not comp["options"], comp)

pid = next(pid for pid, p in cat.products.items() if not p.active_ingredient)
check("brand with no ingredients -> NO_INGREDIENTS", cat.resolve(pid)["status"] == "NO_INGREDIENTS")

# Confirm: a code that is not an option is refused; an unchosen CHOOSE is refused.
pid_choose = next((pid for pid in cat.products if cat.resolve(pid)["status"] == "NEEDS_SELECTION"), None)
if pid_choose is None:
    check("a NEEDS_SELECTION product exists", False)
else:
    comps = cat.resolve(pid_choose)["components"]
    i = next(i for i, c in enumerate(comps) if c["status"] == "CHOOSE")
    check("confirm without choosing is refused", not cat.confirm(pid_choose, {})["ok"])
    check("confirm with a code that is not an option is refused",
          not cat.confirm(pid_choose, {**{j: c["atc"] for j, c in enumerate(comps) if c["atc"]},
                                       i: "Z99ZZ99"})["ok"])
    ok = cat.confirm(pid_choose, {i: comps[i]["options"][0]["atc"]})
    check("confirm with a listed option works", ok["ok"] and comps[i]["options"][0]["atc"] in ok["atc_codes"], ok)

r, c = first(cat, "Telma 40", "Telma 40 mg Tablet")
check("confirm cannot swap a MATCHED code", not cat.confirm(c["product_id"], {0: "A02BC02"})["ok"])

print(f"\n{res['pass']} passed, {res['fail']} failed")
sys.exit(1 if res["fail"] else 0)
