#!/usr/bin/env bash
# Start ARPA for the Android tablet.   bash scripts/start_scribe.sh
source "$(dirname "$0")/_common.sh"
PORT="${PORT:-8000}"
IP="$(lan_ip)"; IP="${IP:-localhost}"
step "ARPA Scribe"
ok "On the tablet (same Wi-Fi) open:  ${BLD}http://$IP:$PORT/scribe${RST}"
ok "On this Mac:                      http://localhost:$PORT/scribe"
warn "No login yet: use only on a private Wi-Fi."
# Auto-reload on code changes by default, so an edit needs no restart.
# RELOAD=0 bash scripts/start_scribe.sh  turns it off.
if [[ "${RELOAD:-1}" == "1" ]]; then
  ok "Auto-reload on: edits to .py / .html restart the server by themselves."
  exec "$PY" -m uvicorn app:app --host 0.0.0.0 --port "$PORT" \
    --reload --reload-dir "$ROOT" --reload-include "*.html"
else
  exec "$PY" -m uvicorn app:app --host 0.0.0.0 --port "$PORT"
fi
