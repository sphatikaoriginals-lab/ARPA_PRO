"""
Which version of the clinical rule data produced a result.

Without this you cannot reconstruct what a prescriber saw, and you cannot tell
whether a reported wrong alert still exists. Every audit response carries it,
and every audit_log row records it.

The version is the newest row in ruleset_releases if the importer has written
one; otherwise it is derived from the shape of the rule tables themselves, so
there is always an answer.
"""
from __future__ import annotations

import hashlib
import logging
import threading

import psycopg

logger = logging.getLogger("arpa.ruleset")

# Tables whose contents define a ruleset. Order matters for the digest.
_RULE_TABLES = (
    "ddi_evidence_rules",
    "nice_review_rules",
    "ingredient_pk_mechanisms",
    "ingredient_target_actions",
    "ingredient_clinical_metadata",
    "ingredient_organ_toxicity",
    "ingredient_renal_thresholds",
    "ingredient_qt_serotonin_registry",
    "ingredient_pregnancy_risks",
)

_lock = threading.Lock()
_cached: str | None = None


def _derive(cur: psycopg.Cursor) -> str:
    parts: list[str] = []
    for table in _RULE_TABLES:
        cur.execute("SELECT to_regclass(%s) IS NOT NULL", (table,))
        row = cur.fetchone()
        if not (row and row[0]):
            parts.append(f"{table}:absent")
            continue
        # Identifier is from the module-level tuple above, never user input.
        cur.execute(f"SELECT COUNT(*) FROM {table}")  # noqa: S608
        count = cur.fetchone()[0]
        parts.append(f"{table}:{count}")
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:10]
    return f"derived-{digest}"


def current(cur: psycopg.Cursor, refresh: bool = False) -> str:
    """Cached per process. Restart (or pass refresh) after a data load."""
    global _cached
    with _lock:
        if _cached is not None and not refresh:
            return _cached
    version: str
    try:
        cur.execute("SELECT to_regclass('ruleset_releases') IS NOT NULL")
        row = cur.fetchone()
        if row and row[0]:
            cur.execute(
                "SELECT ruleset_version FROM ruleset_releases ORDER BY released_at DESC LIMIT 1"
            )
            released = cur.fetchone()
            version = released[0] if released else _derive(cur)
        else:
            version = _derive(cur)
    except Exception as exc:  # noqa: BLE001 - never block an audit over this
        logger.warning("could not determine ruleset version: %s", exc)
        version = "unknown"
    with _lock:
        _cached = version
    return version
