"""
Migration runner.

create_database.py applies the six files in database/ in order. That is a
bootstrap script: it cannot tell you what state a live database is in, and it
cannot move it forward safely. Issue #1 in CLAUDE.md is what that costs -- a
schema file drifted out of step with app.py and the seeder, and clinical
checks silently skipped as a result.

From here on, every schema change ships as a numbered file in migrations/,
is applied exactly once, and is recorded with a checksum so an edited
migration is caught rather than silently re-applied.

    .venv/bin/python migrate.py            # apply anything pending
    .venv/bin/python migrate.py --status   # show what is applied
    .venv/bin/python migrate.py --dry-run  # list pending without applying
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

import psycopg

import config

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

BOOTSTRAP = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    filename    TEXT PRIMARY KEY,
    checksum    TEXT NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""


def _checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _files() -> list[Path]:
    if not MIGRATIONS_DIR.is_dir():
        return []
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


def _applied(cur: psycopg.Cursor) -> dict[str, str]:
    cur.execute("SELECT filename, checksum FROM schema_migrations")
    return {row[0]: row[1] for row in cur.fetchall()}


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply ARPA_Pro schema migrations.")
    parser.add_argument("--status", action="store_true", help="show applied and pending")
    parser.add_argument("--dry-run", action="store_true", help="list pending, apply nothing")
    args = parser.parse_args()

    files = _files()
    if not files:
        print("No migrations found in migrations/.")
        return 0

    with psycopg.connect(config.DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(BOOTSTRAP)
        conn.commit()

        with conn.cursor() as cur:
            applied = _applied(cur)

        pending: list[Path] = []
        for path in files:
            text = path.read_text()
            digest = _checksum(text)
            if path.name in applied:
                if applied[path.name] != digest:
                    print(
                        f"ERROR: {path.name} was already applied but its contents have "
                        f"changed. Migrations are immutable once applied -- add a new "
                        f"file instead of editing this one.",
                        file=sys.stderr,
                    )
                    return 1
                if args.status:
                    print(f"  applied  {path.name}")
                continue
            pending.append(path)

        if args.status or args.dry_run:
            for path in pending:
                print(f"  PENDING  {path.name}")
            print(f"\n  {len(applied)} applied, {len(pending)} pending")
            return 0

        if not pending:
            print(f"Database is up to date ({len(applied)} migrations applied).")
            return 0

        for path in pending:
            text = path.read_text()
            print(f"Applying {path.name} ...", end=" ", flush=True)
            try:
                # One transaction per migration: a failure leaves the database
                # on the last good migration rather than half-way through one.
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.execute(text)
                        cur.execute(
                            "INSERT INTO schema_migrations (filename, checksum) VALUES (%s, %s)",
                            (path.name, _checksum(text)),
                        )
            except Exception as exc:  # noqa: BLE001 - report and stop
                print("FAILED")
                print(f"  {type(exc).__name__}: {exc}", file=sys.stderr)
                print("  No further migrations were applied.", file=sys.stderr)
                return 1
            print("ok")

        print(f"\n  {len(pending)} migration(s) applied.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
