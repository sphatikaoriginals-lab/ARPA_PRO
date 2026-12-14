#!/usr/bin/env bash
# Is ARPA running, and is it reachable from the tablet?
#   bash scripts/check_server.sh
source "$(dirname "$0")/_common.sh"
PORT="${PORT:-8000}"

step "1/4 Is something listening on port $PORT?"
# lsof prints one pid per line; macOS ps wants them comma-separated in one -p.
PIDS="$(lsof -ti "tcp:$PORT" 2>/dev/null | tr '\n' ',' | sed 's/,$//' || true)"
if [[ -n "$PIDS" ]]; then
  ok "yes, process id(s): $PIDS"
  ps -p "$PIDS" -o pid=,command= 2>/dev/null | cut -c1-140 | sed 's/^/    /' || true
else
  warn "nothing is listening on port $PORT"
fi

step "2/4 Any uvicorn process at all?"
if pgrep -fl "uvicorn" >/dev/null 2>&1; then
  pgrep -fl "uvicorn" | sed 's/^/    /'
else
  warn "no uvicorn process is running — the server is not started"
fi

step "3/4 Does the server answer?"
for path in /api/stats /scribe; do
  code="$(curl -s -o /dev/null -m 5 -w '%{http_code}' "http://127.0.0.1:$PORT$path" || echo 000)"
  if [[ "$code" == "200" ]]; then ok "$path -> HTTP 200"
  elif [[ "$code" == "000" ]]; then warn "$path -> no answer (server down or wrong port)"
  else warn "$path -> HTTP $code"; fi
done

step "4/4 Address for the tablet"
IP="$(lan_ip)"
if [[ -n "$IP" ]]; then
  ok "http://$IP:$PORT/scribe   (tablet must be on the same network)"
  code="$(curl -s -o /dev/null -m 5 -w '%{http_code}' "http://$IP:$PORT/api/stats" || echo 000)"
  [[ "$code" == "200" ]] && ok "that address answers from this Mac too" \
                         || warn "this Mac cannot reach $IP:$PORT (HTTP $code) — a firewall may be blocking it"
else
  warn "no network address found — is this Mac on Wi-Fi or Ethernet?"
  echo "    Interfaces seen:"; ifconfig 2>/dev/null | awk '/^[a-z]/{i=$1} /inet /{print "      "i" "$2}' | sed 's/:/ /'
fi
ok "http://localhost:$PORT/scribe   (this Mac)"

echo
if [[ -z "$PIDS" ]]; then
  echo "${BLD}Next:${RST} start it with   bash scripts/start_scribe.sh"
else
  echo "${BLD}Server looks up.${RST} If the tablet still cannot open it, check that both are on the same Wi-Fi"
  echo "and that macOS firewall is not blocking Python (System Settings > Network > Firewall)."
fi
