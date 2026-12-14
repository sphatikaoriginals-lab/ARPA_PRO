"""
The golden set: the interactions ARPA must never miss.

Why this exists separately from test_clinical_rules.py: that suite checks that
the engine behaves correctly. This one checks that the clinical DATA is
actually there. An investor's clinician advisor, or a doctor in clinic, will
test exactly the famous pairs in scripts/golden_set.json.

    .venv/bin/python scripts/test_golden_set.py

Exit code is non-zero only when a pair marked 'required' has no rule. Pairs
marked 'known_gap' are reported and counted, not failed -- that count is the
honest answer to "how much of the interaction data do you have?".
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import PrescriptionAuditRequest, audit_prescription  # noqa: E402

GRN, RED, YEL, DIM, RST = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[0m"
SEVERITY_RANK = {"Contraindicated": 1, "Major": 2, "Moderate": 3, "Minor": 4}


def rule_for(a: str, b: str) -> tuple[str | None, list[str]]:
    """Returns (best severity found, unresolved medicine names)."""
    result = audit_prescription(
        PrescriptionAuditRequest(medicines=[a, b], live_sync=False)
    )
    unresolved = result.get("unresolved_medicines") or []
    best: str | None = None
    for alert in result.get("ddi_alerts") or []:
        sev = alert.get("severity")
        if sev in SEVERITY_RANK and (best is None or SEVERITY_RANK[sev] < SEVERITY_RANK[best]):
            best = sev
    return best, unresolved


def main() -> int:
    data = json.loads((ROOT / "scripts" / "golden_set.json").read_text())
    pairs = data["pairs"]

    failures: list[str] = []
    gaps: list[str] = []
    unresolvable: list[str] = []
    passed = 0

    print(f"\n== Golden set: {len(pairs)} pairs ==\n")
    for entry in pairs:
        a, b = entry["a"], entry["b"]
        label = f"{a} + {b}"
        required = entry.get("status") == "required"
        want = entry.get("expect_min_severity", "Moderate")

        severity, unresolved = rule_for(a, b)

        if unresolved:
            # Not a clinical gap: the molecule is not in the database at all, so
            # the pair was never actually tested. Never let this pass quietly.
            unresolvable.append(f"{label} (not in database: {', '.join(unresolved)})")
            print(f"  {YEL}NO DATA{RST} {label}  {DIM}{', '.join(unresolved)} missing{RST}")
            continue

        if severity is None:
            if required:
                failures.append(f"{label} -- REQUIRED rule is missing")
                print(f"  {RED}FAIL{RST}    {label}  {DIM}no rule; expected {want}{RST}")
            else:
                gaps.append(f"{label} ({entry.get('why','')})")
                print(f"  {DIM}gap{RST}     {label}  {DIM}{entry.get('why','')}{RST}")
            continue

        if SEVERITY_RANK[severity] > SEVERITY_RANK.get(want, 3):
            msg = f"{label} -- rule is {severity}, expected at least {want}"
            if required:
                failures.append(msg)
                print(f"  {RED}FAIL{RST}    {label}  {DIM}{severity} < {want}{RST}")
            else:
                print(f"  {YEL}WEAK{RST}    {label}  {DIM}{severity}, expected {want}{RST}")
            continue

        passed += 1
        print(f"  {GRN}PASS{RST}    {label}  {DIM}{severity}{RST}")

    total = len(pairs)
    print(f"\n  {passed}/{total} covered, {len(gaps)} known gaps, "
          f"{len(unresolvable)} not in database, {len(failures)} failures")

    if unresolvable:
        print(f"\n  {YEL}These pairs could not be tested at all:{RST}", file=sys.stderr)
        for u in unresolvable:
            print(f"    - {u}", file=sys.stderr)

    if failures:
        print(f"\n  {RED}Required rules missing or too weak:{RST}", file=sys.stderr)
        for f in failures:
            print(f"    - {f}", file=sys.stderr)
        return 1

    if gaps:
        print(f"\n  {len(gaps)} tracked gap(s). Add each from a cited source, have a "
              f"clinician review it, then move it to status 'required'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
