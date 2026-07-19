#!/bin/sh
set -eu

python -m alembic upgrade head
exec python -m uvicorn server.app.main:app --host 0.0.0.0 --port 8000 \
  --proxy-headers --forwarded-allow-ips="${WEB_RADIO_TRUSTED_PROXY_IPS:-*}"
