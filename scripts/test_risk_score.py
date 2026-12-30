"""Checks for risk_score.py: the percentage and the label must never disagree.

    .venv/bin/python scripts/test_risk_score.py
"""
import sys
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from risk_score import BANDS, score_audit, score_findings  # noqa: E402

failed = 0


def check(name, ok):
    global failed
    failed += not ok
    print(("  ok    " if ok else "  FAIL  ") + name)


def finding(sev, ev=None, nti=False):
    return {"severity": sev, "evidence": ev, "nti": nti, "text": "x"}


def audit(**kw):
    base = {
        "ddi_alerts": [], "nice_alerts": [], "nrces_safety_profiles": [], "nrces_interaction_mentions": [],
        "shared_targets": [], "active_ingredient_inventory": [{"generic_name": "A", "occurrences": 1, "is_nti": False, "pk_mechanisms": []}],
        "allergy": {"alerts": []}, "checks_skipped": [], "unresolved_medicines": [],
        "phase6_registries": {
            "organ_actionable_by_system": {}, "renal_alerts": [], "pregnancy_alerts": [], "pulmonary_alerts": [],
            "qt_assessment": {"risk_tier": "NONE"}, "serotonin_assessment": {"risk_tier": "NONE"},
        },
    }
    base.update(kw)
    return base


# every severity / evidence / count / patient combination stays inside its band
inside = True
for sev, ev, n, nti, pat in product(BANDS, [None, "High", "Moderate", "Low", "Theoretical"], [1, 2, 9], [False, True], [False, True]):
    r = score_findings([finding(sev, ev, nti)] * n, patient_factor=pat)
    lo, hi, label = BANDS[sev]
    inside &= lo <= r["score"] <= hi and r["label"] == label
check("score always sits inside the band of its label", inside)

worst = score_findings([finding("Minor")] * 9 + [finding("Major", "Low")])
check("worst finding sets the label", worst["label"] == "Major")
check("many minor findings never reach Major", score_findings([finding("Minor")] * 50)["score"] <= 24)
check("more evidence scores higher", score_findings([finding("Major", "High")])["score"] > score_findings([finding("Major", "Low")])["score"])
check("patient factor raises score", score_findings([finding("Major")], patient_factor=True)["score"] > score_findings([finding("Major")])["score"])

s = score_audit(audit(), None)
check("nothing found is not 0% risk", s["categories"]["ddi"]["score"] is None and s["categories"]["ddi"]["status"] == "no_rule")
s = score_audit(audit(checks_skipped=[{"table": "ddi_evidence_rules"}]), None)
check("skipped check reads Not assessed", s["categories"]["ddi"]["status"] == "not_assessed")
s = score_audit(audit(active_ingredient_inventory=[]), None)
check("nothing resolved: all Not assessed", all(c["status"] == "not_assessed" for c in s["categories"].values()))
s = score_audit(audit(nrces_safety_profiles=[{"generic_name": "A"}]), None)
check("ADR monograph alone gets no percentage", s["categories"]["adr"]["status"] == "ungraded" and s["categories"]["adr"]["score"] is None)
s = score_audit(audit(unresolved_medicines=["zzz"], ddi_alerts=[{"severity": "Major", "evidence_grade": "High", "pathway_or_class": "CYP2C9 Inhibition", "drug_a": "A", "drug_b": "B"}]), None)
check("unresolved medicine marks result partial", s["categories"]["ddi"]["partial"])
check("CYP rule also scores under Pharmacokinetics", s["categories"]["pk"]["label"] == "Major")
p6 = audit()["phase6_registries"]
p6["organ_actionable_by_system"] = {"REPRODUCTIVE": [{"risk_tier": "HIGH_ESTABLISHED", "generic_name": "A"}]}
s = score_audit(audit(phase6_registries=p6), None)
check("fetal risk is not scored for a non-pregnant patient", s["categories"]["organ"]["score"] is None)

print(f"\n{'FAILED ' + str(failed) if failed else 'All risk score checks passed'}")
sys.exit(1 if failed else 0)
