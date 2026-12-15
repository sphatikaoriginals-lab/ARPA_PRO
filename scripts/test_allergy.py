"""Regression tests for the drug allergy check.

Run after any change to evaluate_allergies, allergy_classes or the seeder:

    .venv/bin/python scripts/test_allergy.py

Like test_clinical_rules.py, a case whose drug is not in the database is a
FAILURE of the suite, not a pass: a check that did not run has verified nothing.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import PatientContext, PrescriptionAuditRequest, audit_prescription  # noqa: E402

GRN, RED, YEL, DIM, RST = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[0m"
res = {"pass": 0, "fail": 0, "skip": 0}


def check(name, cond, detail=""):
    if cond:
        res["pass"] += 1; print(f"  {GRN}PASS{RST} {name}")
    else:
        res["fail"] += 1; print(f"  {RED}FAIL{RST} {name}  {DIM}{detail}{RST}")


def audit(meds, allergies=None, **kw):
    ctx = PatientContext(allergies=allergies, **kw)
    return audit_prescription(
        PrescriptionAuditRequest(medicines=meds, live_sync=False, patient_context=ctx)
    )


def case(name, meds, allergies, expect):
    r = audit(meds, allergies)
    if r["unresolved_medicines"]:
        res["skip"] += 1
        print(f"  {YEL}SKIP{RST} {name}  (not in database: {', '.join(r['unresolved_medicines'])})")
        return
    expect(name, r)


print("\n== A drug from the class the patient reacted to is contraindicated ==")


def direct(name, r):
    direct_alerts = [a for a in r["allergy"]["alerts"] if a["kind"] == "direct"]
    check(name, bool(direct_alerts), f"-> {r['overall_risk']}, alerts={r['allergy']['alerts']}")
    check(name + " raises the overall tier",
          r["overall_risk"] == "CRITICAL", f"-> {r['overall_risk']}")


case("penicillin allergy + amoxicillin", ["Amoxicillin"], ["penicillin"], direct)
case("sulfa allergy + cotrimoxazole", ["Cotrimoxazole"], ["sulfa drugs"], direct)
case("NSAID allergy + diclofenac", ["Diclofenac"], ["nsaid"], direct)

print("\n== An unrelated drug raises no allergy alert ==")


def quiet(name, r):
    check(name, not r["allergy"]["alerts"],
          f"-> unexpected {r['allergy']['alerts']}")


case("penicillin allergy + metformin", ["Metformin"], ["penicillin"], quiet)
case("sulfa allergy + amlodipine", ["Amlodipine"], ["sulfa"], quiet)

print("\n== An allergy ARPA cannot map is reported, never ignored ==")
r = audit(["Metformin"], ["allergic to shellfish"])
if r["unresolved_medicines"]:
    res["skip"] += 1
    print(f"  {YEL}SKIP{RST} unmatched allergy term (Metformin not in database)")
else:
    check("the unmapped term comes back in unmatched_terms",
          "allergic to shellfish" in r["allergy"]["unmatched_terms"],
          f"-> {r['allergy']['unmatched_terms']}")
    check("and it is counted in the summary",
          r["summary"].get("allergy_terms_not_understood", 0) >= 1)

print("\n== No allergy entered means no allergy claim either way ==")
r = audit(["Metformin"], None)
if r["unresolved_medicines"]:
    res["skip"] += 1
    print(f"  {YEL}SKIP{RST} empty allergy case (Metformin not in database)")
else:
    check("no alerts and no unmatched terms",
          not r["allergy"]["alerts"] and not r["allergy"]["unmatched_terms"])

print(f"\n  {res['pass']} passed, {res['fail']} failed, {res['skip']} skipped")
if res["skip"]:
    print(f"\n  {res['skip']} case(s) could not run because their drugs are missing from the\n"
          f"  database -- those expectations were NOT checked.", file=sys.stderr)
sys.exit(1 if (res["fail"] or res["skip"]) else 0)
