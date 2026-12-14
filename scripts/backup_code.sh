#!/usr/bin/env bash
# Snapshot every source file into backups/code-<timestamp>/, keeping the folder
# layout. Skips the venv, the data dumps and earlier backups.
#   bash scripts/backup_code.sh
#
# Deliberately does NOT depend on the venv, psql or the database: a backup has to
# work on a broken setup, which is exactly when it is needed most.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
GRN=$'\033[32m'; BLD=$'\033[1m'; RST=$'\033[0m'

STAMP="$(date +%Y%m%d-%H%M%S)"
DEST="backups/code-$STAMP"
echo; echo "${BLD}▶ Snapshotting source to $DEST${RST}"
mkdir -p "$DEST"
while IFS= read -r f; do
  mkdir -p "$DEST/$(dirname "$f")"
  cp -p "$f" "$DEST/$f"
done < <(find . \
    -path ./.venv -prune -o -path ./backups -prune -o -path ./.git -prune -o \
    -path ./data_sources -prune -o -name __pycache__ -prune -o \
    -type f \( -name '*.py' -o -name '*.sql' -o -name '*.sh' -o -name '*.html' \
               -o -name '*.md' -o -name '*.txt' -o -name '*.json' -o -name '*.cfg' \) -print | sed 's|^\./||')
N="$(find "$DEST" -type f | wc -l | tr -d ' ')"
echo "  ${GRN}✔${RST} $N files -> $DEST  ($(du -sh "$DEST" | cut -f1))"
echo "  ${GRN}✔${RST} Restore one file:  cp $DEST/<path> <path>"
echo "  ${GRN}✔${RST} Restore everything: cp -R $DEST/. ."
