#!/bin/sh
# solver-cf · scripts/boot.sh · container entrypoint.
# Railway injects PORT. SOLVER_TOKEN must come from a Railway variable: without
# it the API falls back to "no auth" and every route becomes public.
set -eu

if [ -z "${SOLVER_TOKEN:-}" ] && [ "${SOLVER_ALLOW_UNAUTHENTICATED:-0}" != "1" ]; then
  SOLVER_TOKEN="cfsk_$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  export SOLVER_TOKEN
  printf '[boot] SOLVER_TOKEN unset — generated for this boot only: %s\n' "$SOLVER_TOKEN" >&2
  printf '[boot] set SOLVER_TOKEN as a Railway variable to keep it stable\n' >&2
fi

export HOST="${HOST:-0.0.0.0}"
export PORT="${PORT:-8080}"

printf '[boot] solver-cf on %s:%s (chromium=%s, node=%s)\n' \
  "$HOST" "$PORT" "${CHROME_PATH:-autodetect}" "$(node --version 2>/dev/null || echo missing)" >&2

exec python3 -m uvicorn app.main:app --host "$HOST" --port "$PORT" --log-level info
