#!/bin/bash
# Starts the backend (uvicorn) and the website (nginx) in one container.
# - If the backend stops (e.g. its settings aren't filled in yet), it's retried
#   every 10 s and the reason shows in the logs; the website stays up meanwhile
#   and /api calls get a 502 until the backend is back.
# - If nginx stops, the container exits so the host (Easypanel / docker)
#   restarts it.
set -e

# Fill in the backend address; only ${BACKEND_UPSTREAM} is replaced, so nginx's
# own variables ($host, $uri, …) are left alone.
envsubst '${BACKEND_UPSTREAM}' < /etc/nginx/templates/default.conf.template > /etc/nginx/conf.d/default.conf

cd /app/backend
(
  while true; do
    # --proxy-headers: take the visitor's real address from nginx, so per-user
    # limits (e.g. 5 login attempts a minute) don't lump everyone together.
    uvicorn app.main:app --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips 127.0.0.1 \
      || true
    echo "Backend stopped — restarting in 10 s (check the settings / error above)." >&2
    sleep 10
  done
) &

exec nginx -g 'daemon off;'
