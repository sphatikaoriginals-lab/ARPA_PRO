"""Runs known-risky prescriptions through the real audit and checks the alerts appear.
Exit code 1 if any check that could run did not fire."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import PatientContext, PrescriptionAuditRequest, audit_prescription  # noqa: E402

CASES = [
    ("QT: azithromycin + ondansetron", ["azithromycin", "ondansetron"], None,
     lambda r: r["phase6_registries"]["qt_assessment"]["risk_tier"] == "HIGH"),
    ("Kidney: metformin at eGFR 25", ["metformin"], PatientContext(egfr=25),
     lambda r: any(a["severity"] == "Contraindicated" for a in r["phase6_registries"]["renal_alerts"])),
    ("Pregnancy: atorvastatin in pregnancy", ["atorvastatin"], PatientContext(pregnancy_status="Pregnant"),
     lambda r: len(r["phase6_registries"]["pregnancy_alerts"]) > 0),
    ("Serotonin: linezolid + sertraline", ["linezolid", "sertraline"], None,
     lambda r: r["phase6_registries"]["serotonin_assessment"]["risk_tier"] == "CRITICAL"),
]

GRN, RED, YEL, RST = "\033[32m", "\033[31m", "\033[33m", "\033[0m"
failed = skipped = 0
for name, meds, ctx, check in CASES:
    r = audit_prescription(PrescriptionAuditRequest(medicines=meds, live_sync=False, patient_context=ctx))
    if r["unresolved_medicines"]:
        skipped += 1
        print(f"  {YEL}SKIP{RST} {name}  (not in database: {', '.join(r['unresolved_medicines'])})")
    elif check(r):
        print(f"  {GRN}PASS{RST} {name}  -> overall {r['overall_risk']}")
    else:
        failed += 1
        print(f"  {RED}FAIL{RST} {name}  -> overall {r['overall_risk']} (expected alert did not fire)")

print(f"\n  {len(CASES) - failed - skipped} passed, {failed} failed, {skipped} skipped")
if skipped:
    print(
        f"\n  {skipped} case(s) were skipped because their drugs are missing from the "
        f"database -- those checks did not run.",
        file=sys.stderr,
    )
sys.exit(1 if (failed or skipped) else 0)
