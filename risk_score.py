"""Category risk scores for the dashboard scales.

One rule keeps the number and the word from disagreeing: the LABEL is the
severity of the worst finding, and the percentage can only move inside that
label's band. Evidence, number of findings, narrow-therapeutic-index drugs and
patient factors move it within the band, never across it.

This is a severity index, not a probability of harm. The numbers below are
provisional and have NOT been reviewed by a clinician.
"""
from __future__ import annotations

# severity -> (lowest %, highest %, label shown)
BANDS = {
    "Contraindicated": (75, 100, "Critical"),
    "Major": (50, 74, "Major"),
    "Moderate": (25, 49, "Moderate"),
    "Minor": (5, 24, "Minor"),
}
RANK = {"Contraindicated": 0, "Major": 1, "Moderate": 2, "Minor": 3}

# How far up the band each thing pushes, combined as 1 - product(1 - x).
EVIDENCE_PUSH = {"High": 0.60, "Moderate": 0.45, "Low": 0.30, "Theoretical": 0.15}
UNGRADED_EVIDENCE_PUSH = 0.45
EXTRA_FINDING_PUSH = 0.15  # each further finding, at most MAX_EXTRA of them
MAX_EXTRA = 4
NTI_PUSH = 0.20
PATIENT_PUSH = 0.20

ORGAN_TIER = {"HIGH_ESTABLISHED": "Major", "MODERATE_ESTABLISHED": "Moderate"}  # else Minor
ADVISORY = {"High": "Major", "Advisory": "Minor"}
NICE = {"High": "Major", "Moderate": "Moderate"}
BURDEN = {"CRITICAL": "Contraindicated", "HIGH": "Major", "MODERATE": "Moderate", "LOW_MONITOR": "Minor"}
PK_WORDS = ("cyp", "p-gp", "oat", "oct", "bcrp", "pk ", "pk/")


def score_findings(findings: list[dict], patient_factor: bool = False) -> dict:
    """findings: {"severity", "evidence", "nti", "text"}. At least one required."""
    ordered = sorted(
        findings,
        key=lambda f: (RANK[f["severity"]], -EVIDENCE_PUSH.get(f.get("evidence"), UNGRADED_EVIDENCE_PUSH)),
    )
    top = ordered[0]
    lo, hi, label = BANDS[top["severity"]]

    pushes = [EVIDENCE_PUSH.get(top.get("evidence"), UNGRADED_EVIDENCE_PUSH)]
    pushes += [EXTRA_FINDING_PUSH] * min(len(ordered) - 1, MAX_EXTRA)
    if any(f.get("nti") for f in ordered):
        pushes.append(NTI_PUSH)
    if patient_factor:
        pushes.append(PATIENT_PUSH)
    left = 1.0
    for x in pushes:
        left *= 1.0 - x

    reasons = [f"{top['severity']}: {top['text']}"]
    if top.get("evidence"):
        reasons.append(f"evidence {top['evidence']}")
    if len(ordered) > 1:
        reasons.append(f"{len(ordered) - 1} more finding(s)")
    if any(f.get("nti") for f in ordered):
        reasons.append("narrow therapeutic index drug")
    if patient_factor:
        reasons.append("patient factor")
    return {
        "status": "scored",
        "score": lo + round((hi - lo) * (1.0 - left)),
        "label": label,
        "count": len(ordered),
        "reasons": reasons,
    }


def has_patient_factor(ctx) -> bool:
    if ctx is None:
        return False
    return bool(
        (ctx.egfr is not None and ctx.egfr < 60)
        or (ctx.hepatic_status or "").lower() == "abnormal"
        or (ctx.pregnancy_status or "").lower() == "pregnant"
        or (ctx.age is not None and ctx.age >= 65)
        or (ctx.potassium_meq_l is not None and ctx.potassium_meq_l < 3.5)
    )


def _empty(status: str, label: str, count: int = 0, reasons: list[str] | None = None) -> dict:
    return {"status": status, "score": None, "label": label, "count": count, "reasons": reasons or []}


def score_audit(audit: dict, patient_context) -> dict:
    p6 = audit.get("phase6_registries") or {}
    inventory = audit.get("active_ingredient_inventory") or []
    nti_names = {u["generic_name"] for u in inventory if u.get("is_nti")}
    skipped = {s.get("table") for s in audit.get("checks_skipped") or []}
    patient = has_patient_factor(patient_context)
    pregnancy = (getattr(patient_context, "pregnancy_status", "") or "").lower() in ("pregnant", "unknown")

    def item(severity, text, evidence=None, names=()):
        return {"severity": severity, "evidence": evidence, "text": text, "nti": bool(nti_names & set(names))}

    ddi, pk = [], []
    for d in audit.get("ddi_alerts") or []:
        if d.get("severity") not in BANDS:
            continue
        f = item(d["severity"], f"{d['drug_a']} + {d['drug_b']}", d.get("evidence_grade"), (d["drug_a"], d["drug_b"]))
        ddi.append(f)
        if any(w in (d.get("pathway_or_class") or "").lower() for w in PK_WORDS):
            pk.append(f)

    organ = []
    for organ_name, rows in (p6.get("organ_actionable_by_system") or {}).items():
        if organ_name == "REPRODUCTIVE" and not pregnancy:
            continue
        for r in rows:
            organ.append(item(ORGAN_TIER.get(r.get("risk_tier"), "Minor"),
                              f"{r['generic_name']} {organ_name.lower()}", names=(r["generic_name"],)))
    for key in ("renal_alerts", "pregnancy_alerts", "pulmonary_alerts"):
        for r in p6.get(key) or []:
            sev = ADVISORY.get(r.get("severity"), r.get("severity"))
            if sev in BANDS:
                organ.append(item(sev, f"{r['generic_name']} {key.split('_')[0]}", names=(r["generic_name"],)))

    # Pharmacokinetics: a written rule for the pair, plus the mechanism crossings
    # (one drug blocks or induces a pathway another depends on). A crossing a
    # written rule already covers is left out so the same event is not counted twice.
    for c in audit.get("pathway_crossings") or []:
        if c.get("covered_by_rule") or c.get("severity") not in BANDS:
            continue
        pk.append(item(
            c["severity"],
            f"{c['perpetrator']} {c.get('perpetrator_verb', 'affects')} {c['pathway']}, "
            f"which {c['victim']} depends on",
            c.get("evidence_grade"), (c["perpetrator"], c["victim"]),
        ))

    # Enzymes and proteins: the molecular picture. Two drugs acting on one target,
    # and enzymes or transporters that more than one of these drugs stands on.
    enzyme = []
    for t in audit.get("shared_targets") or []:
        opposing = "Opposing" in (t.get("interaction_pattern") or "")
        names = tuple(d.get("generic_name") for d in t.get("drugs") or [])
        enzyme.append(item(
            "Major" if opposing else "Moderate",
            f"{t['target_name']}: {'opposing actions' if opposing else 'additive action'} by "
            f"{t.get('drug_count', 0)} drugs",
            names=names,
        ))
    for load in audit.get("shared_pathway_load") or []:
        names = tuple(d["generic_name"] for d in load["drugs"])
        enzyme.append(item(
            "Moderate" if load.get("has_opposing_roles") else "Minor",
            f"{load['pathway']} is used by {load['drug_count']} of these drugs "
            f"({', '.join(load['roles'])})",
            names=names,
        ))

    adr = []
    for a in (audit.get("allergy") or {}).get("alerts") or []:
        sev = a.get("severity")
        if sev in BANDS:
            kind = "excipient" if a.get("kind") == "excipient" else "allergy"
            adr.append(item(sev, f"{kind}: {a.get('generic_name')} / {a.get('allergy_class')}"))
    # An adverse reaction two of these drugs are both documented to cause is an
    # added burden, not two separate notes.
    organ_overlap: dict[str, list[str]] = {}
    for organ_name, rows in (p6.get("organ_actionable_by_system") or {}).items():
        if organ_name == "REPRODUCTIVE" and not pregnancy:
            continue
        drugs = sorted({r["generic_name"] for r in rows})
        if len(drugs) >= 2:
            organ_overlap[organ_name] = drugs
    for organ_name, drugs in organ_overlap.items():
        adr.append(item(
            "Major" if len(drugs) >= 3 else "Moderate",
            f"{len(drugs)} of these drugs carry documented {organ_name.lower()} reactions "
            f"({', '.join(drugs)})",
            names=tuple(drugs),
        ))

    param = []
    for n in audit.get("nice_alerts") or []:
        if n.get("severity") in NICE:
            param.append(item(NICE[n["severity"]], n.get("rule_name", "NICE rule"),
                              names=n.get("matched_ingredients") or ()))
    for key, name in (("qt_assessment", "QT prolongation"), ("serotonin_assessment", "Serotonin burden")):
        tier = (p6.get(key) or {}).get("risk_tier")
        if tier in BURDEN:
            param.append(item(BURDEN[tier], name))
    for u in inventory:
        if (u.get("occurrences") or 0) >= 2:
            param.append(item("Major" if u.get("is_nti") else "Moderate",
                              f"duplicate {u['generic_name']}", names=(u["generic_name"],)))

    monographs = len(audit.get("nrces_safety_profiles") or []) + len(audit.get("nrces_interaction_mentions") or [])
    pathways = sum(len(u.get("pk_mechanisms") or []) for u in inventory) + len(audit.get("shared_targets") or [])

    # category -> (graded findings, ungraded record count, tables the check needs)
    plan = {
        "ddi": (ddi, 0, ("ddi_evidence_rules",)),
        "adr": (adr, monographs + len(audit.get("adverse_effects_ranked") or []),
                ("ingredient_clinical_metadata", "allergy_classes")),
        "organ": (organ, 0, ("ingredient_organ_toxicity", "ingredient_renal_thresholds", "ingredient_pregnancy_risks")),
        "enzyme": (enzyme, pathways, ("ingredient_pk_mechanisms", "ingredient_target_actions")),
        "pk": (pk, 0, ("ddi_evidence_rules", "ingredient_pk_mechanisms")),
        "param": (param, 0, ("nice_review_rules", "ingredient_qt_serotonin_registry")),
    }
    categories = {}
    for key, (findings, ungraded, tables) in plan.items():
        missing = skipped.intersection(tables)
        if not inventory:
            out = _empty("not_assessed", "Not assessed")
        elif findings:
            out = score_findings(findings, patient)
        elif missing:
            out = _empty("not_assessed", "Not assessed", reasons=["check could not run"])
        elif ungraded:
            out = _empty("ungraded", "Not graded", ungraded, ["records carry no severity grade"])
        else:
            out = _empty("no_rule", "No rule matched")
        out["partial"] = bool(missing or audit.get("unresolved_medicines"))
        categories[key] = out

    return {"categories": categories, "note": "Severity index, not a probability. Weights not yet clinically reviewed."}
