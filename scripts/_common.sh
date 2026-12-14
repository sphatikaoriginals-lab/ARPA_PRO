# Shared helpers for ARPA scripts. Sourced, not run.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

RED=$'\033[31m'; GRN=$'\033[32m'; YEL=$'\033[33m'; BLD=$'\033[1m'; RST=$'\033[0m'
step() { echo; echo "${BLD}▶ $*${RST}"; }
ok()   { echo "  ${GRN}✔${RST} $*"; }
warn() { echo "  ${YEL}!${RST} $*"; }
die()  { echo "  ${RED}✘ $*${RST}"; exit 1; }

# Database from .env (ARPA_DATABASE_URL), default dbname=arpa_pro
DB="dbname=arpa_pro"
if [[ -f .env ]]; then
  line="$(grep -E '^ARPA_DATABASE_URL=' .env | tail -1 || true)"
  if [[ -n "$line" ]]; then DB="${line#ARPA_DATABASE_URL=}"; DB="${DB%\"}"; DB="${DB#\"}"; DB="${DB%\'}"; DB="${DB#\'}"; fi
fi

PY="$ROOT/.venv/bin/python"
[[ -x "$PY" ]] || die "Python venv not found at .venv. Create it: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
command -v psql >/dev/null || die "psql not found. Install: brew install postgresql@17"
psql "$DB" -qtAc "SELECT 1" >/dev/null 2>&1 || die "Cannot connect to PostgreSQL ($DB). Start it: brew services start postgresql@17"

SCHEMA_FILES=(
  database/schema.sql
  database/atc_schema.sql
  database/02_clinical_metadata.sql
  database/03_ddi_evidence_and_mechanisms.sql
  database/04_molecular_targets_and_pathways.sql
  database/05_organ_toxicity_and_clinical_registries.sql
  database/06_fuzzy_matching.sql
)

# The LAN address the tablet should use. en0/en1 is not always Wi-Fi (Ethernet,
# USB tethering, a dock), so ask the routing table which interface is actually in
# use, then fall back to scanning every interface for a private address.
lan_ip() {
  local iface ip
  iface="$(route -n get default 2>/dev/null | awk '/interface:/{print $2; exit}')"
  if [[ -n "$iface" ]]; then
    ip="$(ipconfig getifaddr "$iface" 2>/dev/null || true)"
    [[ -n "$ip" ]] && { echo "$ip"; return; }
  fi
  for i in en0 en1 en2 en3 en4 en5 en6 en7 en8 bridge100; do
    ip="$(ipconfig getifaddr "$i" 2>/dev/null || true)"
    [[ -n "$ip" ]] && { echo "$ip"; return; }
  done
  ifconfig 2>/dev/null | awk '/inet /{print $2}' \
    | grep -vE '^(127\.|169\.254\.)' | head -1
}
