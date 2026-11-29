#!/data/data/com.termux/files/usr/bin/bash
# solver-cf · run.sh · Termux/Android
# Starts the API. Token is auto-generated on first boot into .solver_token.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f .solver_token ] && [ -z "${SOLVER_TOKEN:-}" ]; then
  python3 - <<'PY'
import secrets, pathlib
p = pathlib.Path('.solver_token')
p.write_text('cfsk_' + secrets.token_urlsafe(32) + '\n')
p.chmod(0o600)
print('generated .solver_token')
PY
fi

export SOLVER_TOKEN="${SOLVER_TOKEN:-$(cat .solver_token)}"
export PORT="${PORT:-8123}"
export HOST="${HOST:-127.0.0.1}"
export PYTHONUNBUFFERED=1

echo "solver-cf on http://$HOST:$PORT  (docs: /docs)"
exec python3 -m uvicorn app.main:app --host "$HOST" --port "$PORT" --log-level info
