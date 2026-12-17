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
    codes = [o["atc"] for o in comp["options"]] + ([comp["atc"]] if comp["atc"] else [])
    check("oral phenylephrine is never given an eye (S01) or nasal (R01A) code",
          not any(c.startswith(("S01", "R01A")) for c in codes), comp)
    check("oral phenylephrine -> R01BA03 from the WHO list, marked as such",
          comp["atc"] == "R01BA03" and comp["source"] == "who_atc", comp)

pid = next(pid for pid, p in cat.products.items() if not p.active_ingredient)
check("brand with no ingredients -> NO_INGREDIENTS", cat.resolve(pid)["status"] == "NO_INGREDIENTS")

# Confirm: a code that is not an option is refused; an unchosen CHOOSE is refused.
pid_choose = next((pid for pid in cat.products if cat.resolve(pid)["status"] == "NEEDS_SELECTION"), None)
if pid_choose is None:
    check("a NEEDS_SELECTION product exists", False)
else:
    comps = cat.resolve(pid_choose)["components"]
    i = next(i for i, c in enumerate(comps) if c["status"] == "CHOOSE")
    unchosen = cat.confirm(pid_choose, {})
    check("confirm without an ATC choice works but leaves that ATC unresolved, not guessed",
          unchosen["ok"] and comps[i]["ingredient"] in unchosen["atc_unresolved"]
          and all(c["atc"] is None for c in unchosen["components"] if c["status"] == "CHOOSE"), unchosen)
    check("confirm with a code that is not an option is refused",
          not cat.confirm(pid_choose, {**{j: c["atc"] for j, c in enumerate(comps) if c["atc"]},
                                       i: "Z99ZZ99"})["ok"])
    ok = cat.confirm(pid_choose, {i: comps[i]["options"][0]["atc"]})
    check("confirm with a listed option works", ok["ok"] and comps[i]["options"][0]["atc"] in ok["atc_codes"], ok)

r, c = first(cat, "Telma 40", "Telma 40 mg Tablet")
check("confirm cannot swap a MATCHED code", not cat.confirm(c["product_id"], {0: "A02BC02"})["ok"])

print("\nWHO ATC fallback")
check("fallback loaded", cat.fallback_error is None and len(cat.atc_index) > 1000, cat.fallback_error)
r, c = first(cat, "Mucolite", "Mucolite")
if c is None:
    check("Mucolite in Apollo", False)
else:
    a = c["atc"]
    check("ambroxol (not in sheet) -> R05CB06 from WHO, mouth code R02AD05 not offered",
          a["atc_codes"] == ["R05CB06"] and a["uses_who_fallback"]
          and a["components"][0]["source"] == "who_atc", a)
r, c = first(cat, "Oscold Plus", "Oscold Plus")
src = {x["ingredient"]: x["source"] for x in c["atc"]["components"]} if c else {}
check("sheet codes stay from the sheet, WHO only fills gaps",
      src.get("paracetamol") == "arpa_sheet" and src.get("diphenhydramine") == "who_atc", src)
check("ingredient in neither list stays missing, named",
      any(x["ingredient"] == "levosalbutamol" and x["status"] == "NOT_IN_ATC_SHEET" and x["atc"] is None
          for x in first(cat, "Ascoril LS", "Ascoril LS")[1]["atc"]["components"]))

# A broken database must be reported, not skipped quietly.
from apollo_atc import Catalogue  # noqa: E402
import config  # noqa: E402
broken = Catalogue(config.APOLLO_CSV, config.ATC_XLSX, "dbname=arpa_no_such_db_xyz").load()
pid = c["product_id"] if c else None
b = broken.resolve(pid) if pid else {}
check("fallback down -> fallback_error set and shown in the result",
      bool(broken.fallback_error) and b.get("fallback_error")
      and any("WHO fallback unavailable" in x["message"] for x in b.get("components", [])), b.get("fallback_error"))
check("fallback down -> no WHO code is invented", not b.get("uses_who_fallback"))

print("\nPrecise ingredients and strength")
from apollo_atc import apollo_strengths, xlsx_amount_text, amounts_belong  # noqa: E402
check("Apollo units read per ingredient",
      apollo_strengths("AMOXYCILLIN+ CLAVULANIC ACID-500+ 125MG+ MG")
      == [{"name": "AMOXYCILLIN", "amount": 500.0, "unit": "mg"},
          {"name": "CLAVULANIC ACID", "amount": 125.0, "unit": "mg"}])
check("Apollo % w/w and IU read",
      [x["unit"] for x in apollo_strengths("CALCIUM CARBONATE+ VITAMIN D3-500+ 250MG+ IU")] == ["mg", "iu"]
      and apollo_strengths("MOXIFLOXACIN-0.5% W/V")[0]["unit"] == "% w/v")
check("Apollo strength count mismatch -> no value assigned",
      all(x["amount"] is None for x in apollo_strengths("A+ B-5MG")))
check("xlsx per-volume amount kept as written",
      xlsx_amount_text("Amoxicillin + Clavulanic acid Dry Syrup 125 mg + 31.25 /5 ml", 31.25) == "31.25/5 ml"
      and xlsx_amount_text("Cefprozil Oral Suspension 250mg per 5ml", 250) == "250 mg/5 ml")
f = "Tolperisone Hydrochloride 150mg and Diclofenac Sodium 50mg Tablets"
check("value on the right ingredient accepted", amounts_belong(f, [["diclofenac"], ["tolperisone"]], [50, 150]))
check("values swapped between ingredients rejected", not amounts_belong(f, [["diclofenac"], ["tolperisone"]], [150, 50]))
f = "Tenofovir Disoproxil Fumarate + Lamivudine + Efavirenz Tablet 300 mg + 300 mg + 600 mg"
check("list layout: swapped values rejected",
      not amounts_belong(f, [["efavirenz"], ["lamivudine"], ["tenofovir"]], [300, 300, 600]))

for q, name, src, want in [
    ("Augmentin 625 Duo", "Augmentin 625 Duo", "xlsx", {"Amoxicillin": "500 mg", "Clavulanic acid": "125 mg"}),
    ("Tolset D", "Tolset D", "xlsx", {"Tolperisone": "150 mg", "Diclofenac": "50 mg"}),
    ("Moxrest", "Moxrest Eye Drops", "xlsx", {"Moxifloxacin": "0.5% w/v"}),
    ("Dolo 650", "Dolo-650", "xlsx", {"Paracetamol": "650 mg"}),
    ("Theocof AF", "Theocof AF", "apollo", {"Ambroxol": "15 mg/5 ml", "Guaifenesin": "50 mg/5 ml"}),
]:
    r, c = first(cat, q, name)
    if c is None:
        check(f"{q}: found in Apollo", False)
        continue
    ing = c["ingredients"]
    got = {(x["standard_name"] or x["name"]): x["text"] for x in ing["items"]}
    check(f"{q}: values from {src}", ing["source"] == src and all(got.get(k) == v for k, v in want.items()),
          (ing["source"], got))
pid = next(pid for pid, p in cat.products.items() if not p.active_ingredient)
r, c = first(cat, "Metozox 50 ER", "Metozox")
names = [x["name"] for x in c["ingredients"]["items"]] if c else []
check("salt kept in the displayed name (succinate vs tartrate matters)",
      any("succinate" in n.lower() or "tartrate" in n.lower() for n in names), names)
bad = [cat.products[pid].drug_name for pid, pr in cat.products.items()
       if pr.active_ingredient.upper().startswith("METOPROLOL SUCCINATE-")
       and "azelnidipine" in (cat.ingredients(pid).get("formulation") or "").lower()]
check("a combination row (azelnidipine + metoprolol) never matches a metoprolol-only brand", not bad, bad[:5])
from apollo_atc import amount_count  # noqa: E402
check("per-volume figures are not counted as ingredient amounts",
      amount_count("Cefprozil Oral Suspension 250mg per 5ml") == 1
      and amount_count("Azelnidipine 16mg + Metoprolol Succinate 50mg (SR) Tablets") == 2)
from apollo_atc import fmt_num, is_modified_release, unit_class, units_agree  # noqa: E402
check("large amounts never shown as 1e+06", fmt_num(1_000_000.0) == "1000000" and fmt_num(0.005) == "0.005")
check("release marker must be a whole word ('Pr' in a brand is not one)",
      not is_modified_release("Precovin 75 mg Capsule") and is_modified_release("Metozox 50 ER Tablet")
      and is_modified_release("Telma 40 XL"))
check("unit classes", unit_class("mg/5 ml") == "mg" and unit_class("% w/v") == "%" and unit_class("I.U") == "iu")
check("same number in another unit is not a match",
      not units_agree("% w/v", " mg") and not units_agree("mg", " mcg") and units_agree("mg/5 ml", " mg"))
for q, n, src, want in [
    ("Coverit 5%", "Coverit", "xlsx", ["5%"]),             # was matched to 'Minoxidil 5Mg Tablet'
    ("EFCOBA 500", "EFCOBA", "apollo", ["500 mg"]),        # xlsx has 500 mcg: conflict flagged
]:
    r, c = first(cat, q, n)
    ing = c["ingredients"] if c else {}
    check(f"{q}: {src} {want}", c is not None and ing["source"] == src
          and [x["text"] for x in ing["items"]] == want, ing)
r, c = first(cat, "EFCOBA 500", "EFCOBA")
check("unit conflict between Apollo and xlsx is flagged", bool(c and c["ingredients"].get("unit_conflict"))
      and "CHECK THE UNIT" in c["ingredients"]["message"])
r, c = first(cat, "Bpg 1000000", "Bpg")
check("1000000 IU shown in full", c is not None and c["ingredients"]["items"][0]["text"] == "1000000 iu",
      c and c["ingredients"]["items"])
check("no ingredients -> source none, nothing invented", cat.ingredients(pid)["source"] == "none"
      and cat.ingredients(pid)["items"] == [])

print("\nApollo brands in the database (importers/import_apollo_brands.py)")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "importers"))
from import_apollo_brands import key_usable  # noqa: E402
check("salt-stripped fragments never link two medicines",
      not key_usable("l") and not key_usable("disodium hydrogen") and key_usable("metoprolol"))
import psycopg  # noqa: E402
import config  # noqa: E402
with psycopg.connect(config.DATABASE_URL) as conn, conn.cursor() as cur:
    cur.execute("SELECT count(*) FROM drug_products WHERE product_id LIKE 'APL%'")
    n_apl = cur.fetchone()[0]
    cur.execute("""SELECT count(*) FROM drug_products p WHERE p.product_id LIKE 'APL%'
                   AND NOT EXISTS (SELECT 1 FROM product_ingredients pi WHERE pi.product_id = p.product_id)""")
    empty = cur.fetchone()[0]
check("Apollo brands are loaded", n_apl > 100_000, n_apl)
check("no Apollo brand is loaded without ingredients", empty == 0, empty)
from app import PrescriptionAuditRequest, audit_prescription  # noqa: E402
a = audit_prescription(PrescriptionAuditRequest(medicines=["Theocof AF"], live_sync=False))
comp = a["resolved_medicines"][0]["composition"] if a["resolved_medicines"] else []
check("main-page audit uses the Apollo brand with its strengths",
      len(comp) == 5 and any(c["strength_display"] == "15 mg/5 ml" for c in comp), comp)

print(f"\n{res['pass']} passed, {res['fail']} failed")
sys.exit(1 if res["fail"] else 0)
