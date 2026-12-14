#!/usr/bin/env bash
# Stop whatever is serving ARPA on this port, then start it again.
#   bash scripts/restart_server.sh
source "$(dirname "$0")/_common.sh"
PORT="${PORT:-8000}"

step "Stopping anything on port $PORT"
PIDS="$(lsof -ti "tcp:$PORT" 2>/dev/null | tr '\n' ' ' || true)"
if [[ -n "$PIDS" ]]; then
  # shellcheck disable=SC2086
  kill $PIDS 2>/dev/null || true
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    sleep 0.4
    [[ -z "$(lsof -ti "tcp:$PORT" 2>/dev/null)" ]] && break
  done
  LEFT="$(lsof -ti "tcp:$PORT" 2>/dev/null | tr '\n' ' ' || true)"
  if [[ -n "$LEFT" ]]; then
    warn "still running, forcing: $LEFT"
    # shellcheck disable=SC2086
    kill -9 $LEFT 2>/dev/null || true
    sleep 1
  fi
  ok "stopped ($PIDS)"
else
  ok "nothing was running"
fi

exec bash "$ROOT/scripts/start_scribe.sh"
