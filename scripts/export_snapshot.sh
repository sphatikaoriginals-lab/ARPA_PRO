#!/usr/bin/env bash
# Export the database as plain SQL so Claude's workspace (PostgreSQL 16) can load
# an exact copy and run real tests.   bash scripts/export_snapshot.sh
# Contains drug reference data only; the app stores no patient records yet.
source "$(dirname "$0")/_common.sh"
mkdir -p backups
OUT="backups/arpa_pro_snapshot.sql.gz"
step "Exporting $DB to $OUT"
pg_dump "$DB" -Fp --no-owner --no-privileges | gzip -6 > "$OUT"
ok "$(du -h "$OUT" | cut -f1)  $OUT"
ok "Tell Claude: snapshot ready"
