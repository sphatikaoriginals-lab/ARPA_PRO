"""Regression tests for ARPA's clinical rules. Run after any change to app.py,
salt_forms.py or the registries:

    .venv/bin/python scripts/test_clinical_rules.py

Each case states a clinical expectation. A case whose drugs are not in the
database is SKIPped, never silently passed.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import (  # noqa: E402
    PatientContext, PrescriptionAuditRequest, audit_prescription, split_organ_findings,
)
from salt_forms import base_moiety, merge_salt_duplicates, moiety_key as _moiety_key  # noqa: E402

GRN, RED, YEL, RST = "\033[32m", "\033[31m", "\033[33m", "\033[0m"
results = {"pass": 0, "fail": 0, "skip": 0}


def check(name, cond, detail=""):
    if cond:
        results["pass"] += 1
        print(f"  {GRN}PASS{RST} {name}")
    else:
        results["fail"] += 1
        print(f"  {RED}FAIL{RST} {name}  {detail}")


def audit(meds, ctx=None):
    return audit_prescription(PrescriptionAuditRequest(medicines=meds, live_sync=False, patient_context=ctx))


def clinical(name, meds, ctx, expect):
    r = audit(meds, ctx)
    if r["unresolved_medicines"]:
        results["skip"] += 1
        print(f"  {YEL}SKIP{RST} {name}  (not in database: {', '.join(r['unresolved_medicines'])})")
        return
    check(name, expect(r), f"-> overall {r['overall_risk']}")


print("\n== Patient-safety registries must fire ==")
clinical("QT: azithromycin + ondansetron -> HIGH", ["azithromycin", "ondansetron"], None,
         lambda r: r["phase6_registries"]["qt_assessment"]["risk_tier"] == "HIGH")
clinical("Kidney: metformin at eGFR 25 -> contraindicated", ["metformin"], PatientContext(egfr=25),
         lambda r: any(a["severity"] == "Contraindicated" for a in r["phase6_registries"]["renal_alerts"]))
clinical("Pregnancy: atorvastatin -> alert", ["atorvastatin"], PatientContext(pregnancy_status="Pregnant"),
         lambda r: len(r["phase6_registries"]["pregnancy_alerts"]) > 0)
clinical("Serotonin: linezolid + sertraline -> CRITICAL", ["linezolid", "sertraline"], None,
         lambda r: r["phase6_registries"]["serotonin_assessment"]["risk_tier"] == "CRITICAL")
clinical("eGFR not entered -> renal rules reported as unverified", ["metformin"], None,
         lambda r: len(r["phase6_registries"]["renal_unverified_drugs"]) > 0)

print("\n== Salt forms are one moiety, different molecules are not ==")
check("levothyroxine sodium -> levothyroxine", base_moiety("Levothyroxine Sodium") == "levothyroxine")
check("valproate sodium -> valproic acid", base_moiety("Valproate sodium") == "valproic acid")
check("clavulanate potassium -> clavulanic acid", base_moiety("Clavulanate potassium") == "clavulanic acid")
check("sodium chloride stays itself", base_moiety("Sodium chloride") == "sodium chloride")
check("sodium citrate stays itself", base_moiety("Sodium citrate") == "sodium citrate")
check("two counter-ion salts are not merged",
      len(merge_salt_duplicates([
          {"generic_name": "Sodium chloride", "atc_code": "B05CB01", "strength_numeric": 9.0, "strength_unit": "mg"},
          {"generic_name": "Sodium citrate", "atc_code": "B05CB02", "strength_numeric": 9.0, "strength_unit": "mg"},
      ])) == 2)
check("base + salt merge into one row",
      len(merge_salt_duplicates([
          {"generic_name": "Levothyroxine", "atc_code": "H03AA01", "strength_numeric": 50.0, "strength_unit": "mcg"},
          {"generic_name": "Levothyroxine sodium", "atc_code": None, "strength_numeric": 50.0, "strength_unit": "mcg"},
      ])) == 1)
check("different strengths are never merged",
      len(merge_salt_duplicates([
          {"generic_name": "Valproate sodium", "atc_code": "N03AG01", "strength_numeric": 333.0, "strength_unit": "mg"},
          {"generic_name": "Valproic acid", "atc_code": None, "strength_numeric": 145.0, "strength_unit": "mg"},
      ])) == 2)

print("\n== Alert prioritisation keeps the panel readable ==")
HIGH = {"ingredient_id": "I1", "generic_name": "paracetamol", "risk_tier": "HIGH_ESTABLISHED"}
MOD1 = {"ingredient_id": "I2", "generic_name": "amoxicillin", "risk_tier": "MODERATE_ESTABLISHED"}
MOD2 = {"ingredient_id": "I3", "generic_name": "pantoprazole", "risk_tier": "MODERATE_ESTABLISHED"}
act, ref = split_organ_findings({"HEPATOTOXICITY": [MOD1, MOD2]}, PatientContext())
check("several moderate entries alone are reference, not alerts", not act and len(ref["HEPATOTOXICITY"]) == 2)
act, _ = split_organ_findings({"HEPATOTOXICITY": [HIGH, MOD1]}, PatientContext())
check("a high-risk drug is always an alert", len(act.get("HEPATOTOXICITY", [])) == 1)
act, _ = split_organ_findings({"NEPHROTOXICITY": [MOD1, MOD2]}, PatientContext(egfr=38))
check("low eGFR promotes kidney findings to alerts", len(act.get("NEPHROTOXICITY", [])) == 2)
act, _ = split_organ_findings({"REPRODUCTIVE": [MOD1]}, PatientContext(pregnancy_status="Not pregnant"))
check("reproductive findings stay quiet when not pregnant", not act)
act, _ = split_organ_findings({"REPRODUCTIVE": [MOD1]}, PatientContext(pregnancy_status="Pregnant"))
check("reproductive findings alert in pregnancy", len(act.get("REPRODUCTIVE", [])) == 1)

print("\n== A doctor-confirmed item is never re-guessed ==")
r = audit(["azithromycin"])
if r["unresolved_medicines"]:
    results["skip"] += 1
    print(f"  {YEL}SKIP{RST} confirmed generic resolves to that molecule only")
else:
    names = [u["generic_name"].lower() for u in r["active_ingredient_inventory"]]
    check("confirmed generic resolves to that molecule only", names == ["azithromycin"], f"-> {names}")

print("\n== An incomplete analysis must say so ==")
import app as _app  # noqa: E402

r = audit(["Dolo 650"])
check("a healthy database skips no checks", r["summary"]["checks_skipped_count"] == 0,
      f"-> {r['checks_skipped']}")

_real_sync = _app.sync_eka_search_to_db
_app.sync_eka_search_to_db = lambda *a, **k: (_ for _ in ()).throw(ConnectionError("Eka API unreachable"))
try:
    r = audit_prescription(PrescriptionAuditRequest(medicines=["Zzqunknownbrand"], live_sync=True))
    check("a failed brand lookup is reported, not swallowed", len(r["sync_errors"]) == 1, f"-> {r['sync_errors']}")
    check("nothing resolved is NOT_ASSESSED, never LOW", r["overall_risk"] == "NOT_ASSESSED", f"-> {r['overall_risk']}")
finally:
    _app.sync_eka_search_to_db = _real_sync

print("\n== No rule is never reported as low risk ==")


def molecules(r):
    return sorted(i["generic_name"].lower() for i in r["active_ingredient_inventory"])


r = audit(["trypan blue", "xylitol"])
check("a pair with no rule is NO_RULE_MATCHED, never LOW", r["overall_risk"] == "NO_RULE_MATCHED", f"-> {r['overall_risk']}")
check("the unruled pair is named", r["summary"]["ddi_pairs_without_rule"] == 1 == len(r["coverage"]["pairs_without_rule"]))
r = audit(["paracetamol"], PatientContext(pregnancy_status="Pregnant"))
check("a drug with no pregnancy record is named", r["coverage"]["no_pregnancy_record"] == ["Paracetamol"]
      or bool(r["phase6_registries"]["pregnancy_alerts"]), f"-> {r['coverage']}")
r = audit(["warfarin", "fluconazole"])
check("a pair that has a rule is not listed as a gap", r["coverage"]["pairs_without_rule"] == [])

print("\n== A look-alike name is never accepted as the medicine ==")
for typed, expected in [
    ("sodium valproate", "valproic acid"), ("potassium chloride", "potassium chloride"),
    ("carbamazepine", "carbamazepine"), ("cyclosporine", "cyclosporine"), ("midazolam", "midazolam"),
    ("theophylline", "theophylline"), ("ethinylestradiol", "ethinylestradiol"),
    ("clarithromycin", "clarithromycin"), ("clarithromycin 500", "clarithromycin"),
    ("adrenaline", "epinephrine"), ("thyroxine", "levothyroxine"),
]:
    r = audit([typed])
    check(f"{typed} -> {expected}", [base_moiety(m) for m in molecules(r)] == [expected], f"-> {molecules(r)}")
r = audit(["azithromicinn"])
check("a misspelling is refused with suggestions, not guessed",
      r["unresolved_medicines"] == ["azithromicinn"] and bool(r["unresolved_suggestions"]), f"-> {r['resolved_medicines']}")

print("\n== A rule reaches every salt of its molecule ==")


def products_of(ingredient):
    import psycopg
    with psycopg.connect(_app.DEFAULT_DB_URL) as conn, conn.cursor() as cur:
        cur.execute("""SELECT p.product_id, p.brand_name::text FROM drug_products p
                       JOIN product_ingredients pi USING (product_id) JOIN ingredients i USING (ingredient_id)
                       WHERE LOWER(i.generic_name::text) = LOWER(%s) AND pi.is_active
                         AND (SELECT COUNT(*) FROM product_ingredients x WHERE x.product_id = p.product_id AND x.is_active) = 1
                       ORDER BY 1 LIMIT 1""", (ingredient,))
        return cur.fetchone()


def audit_salts(salts, ctx=None):
    found = [products_of(s) for s in salts]
    if not all(found):
        return None
    return audit_prescription(PrescriptionAuditRequest(
        medicines=[f[1] for f in found], live_sync=False, patient_context=ctx,
        confirmed_items=[_app.ConfirmedItem(name=f[1], kind="brand", product_id=f[0]) for f in found]))


for name, salts, ctx, expect in [
    ("Clopidogrel bisulfate + omeprazole", ["Clopidogrel bisulfate", "Omeprazole"], None, lambda r: r["ddi_alerts"]),
    ("Escitalopram oxalate + linezolid", ["Escitalopram oxalate", "Linezolid"], None,
     lambda r: r["phase6_registries"]["serotonin_assessment"]["risk_tier"] == "CRITICAL"),
    ("Valproate sodium in pregnancy", ["Valproate sodium"], PatientContext(pregnancy_status="Pregnant"),
     lambda r: r["phase6_registries"]["pregnancy_alerts"]),
    ("Sildenafil + nitroglycerin (GTN)", ["Sildenafil", "Nitroglycerin"], None, lambda r: r["overall_risk"] == "CRITICAL"),
]:
    r = audit_salts(salts, ctx)
    if r is None:
        results["skip"] += 1
        print(f"  {YEL}SKIP{RST} {name}  (no single-ingredient product)")
    else:
        check(name, bool(expect(r)), f"-> {r['overall_risk']}")
check("tenofovir alafenamide keeps its own kidney limits", _moiety_key("Tenofovir alafenamide") != _moiety_key("Tenofovir disoproxil"))

print("\n== The AI brief is never handed invalid or silently cut JSON ==")
import json as _json  # noqa: E402

small = {"overall_risk": "HIGH", "ddi_alerts": [{"a": 1}]}
text, omitted = _app.trim_audit_payload(small)
check("a small payload is passed through untouched", _json.loads(text) == small and omitted == 0)
big = {"overall_risk": "HIGH", "ddi_alerts": [{"drug_a": "x" * 300, "drug_b": "y" * 300} for _ in range(40)]}
text, omitted = _app.trim_audit_payload(big)
check("an oversized payload stays valid JSON", isinstance(_json.loads(text), dict))
check("dropped alerts are counted, not lost silently", omitted == 40 - len(_json.loads(text)["ddi_alerts"]))

# ---------------------------------------------------------------------------
# Organ toxicity: a label paragraph is not an organ mechanism
# ---------------------------------------------------------------------------
print("\nOrgan toxicity separates real mechanisms from copied label text")
r = audit(["Aceclofenac", "Warfarin"])
p6 = r.get("phase6_registries", {})
rows = [x for v in p6.get("organ_toxicity_by_system", {}).values() for x in v]
if not rows:
    check("organ rows came back for aceclofenac + warfarin", False, "no rows")
else:
    check("no mojibake reaches the organ findings",
          not any(ch in (x["mechanism"] or "") for x in rows for ch in "\u00c3\u00c2\u00e2"),
          "the same cp1252 damage that printed on the liver card")

    generic = [x for x in rows if x["mechanism_is_label_text"]]
    specific = [x for x in rows if not x["mechanism_is_label_text"]]
    check("a paragraph pasted into several organ systems is marked as label text",
          len(generic) >= 4, f"{len(generic)} marked")
    check("a mechanism written for one organ is NOT marked as label text",
          any("prostaglandin" in (x["mechanism"] or "").lower() for x in specific),
          "the NSAID AKI mechanism must survive as a real finding")

    warfarin_liver = [x for x in rows
                      if x["organ_system"] == "HEPATOTOXICITY" and x["generic_name"] == "Warfarin"]
    check("warfarin's liver 'mechanism' is recognised as label text",
          bool(warfarin_liver) and warfarin_liver[0]["mechanism_is_label_text"],
          "it is a contraindications list and says nothing about the liver")

    actionable = p6.get("organ_actionable_by_system", {})
    flagged = [k for k, v in actionable.items() if v]
    check("only the systems with a real mechanism need action",
          sorted(flagged) == ["NEPHROTOXICITY", "REPRODUCTIVE"], str(sorted(flagged)))
    check("nothing is dropped: the rest is kept as a reference profile",
          sum(len(v) for v in p6.get("organ_reference_by_system", {}).values()) >= 6,
          "a finding that is not actionable must still be reachable")

print(f"\n  {results['pass']} passed, {results['fail']} failed, {results['skip']} skipped")

# A SKIP means the drug was not in the database, so the clinical expectation was
# never actually checked. A broken data load therefore used to produce a wall of
# green-looking skips and a zero exit code. Skips are failures here: if a case
# cannot run, the suite has not verified what it claims to verify.
if results["skip"]:
    print(
        f"\n  {results['skip']} case(s) could not run because their drugs are missing "
        f"from the database. The clinical expectations in those cases were NOT checked.\n"
        f"  Load the data (bash scripts/fix_safety_tables.sh) and run this again.",
        file=sys.stderr,
    )
sys.exit(1 if (results["fail"] or results["skip"]) else 0)
