# Whole app in ONE container: the Vite/React build served by nginx, plus the
# FastAPI backend, which nginx reaches at 127.0.0.1:8000 for /api/*.
#
# One service is all a host like Easypanel needs: point the domain at port 80,
# put the backend settings (DATABASE_URL, SECRET_KEY, API keys — see
# backend/.env.example) in the service's environment, and redeploy. No .env
# file is ever copied into this image.

# ── Build the website ───────────────────────────────────────────────────────
FROM node:20-alpine AS build
WORKDIR /app

COPY package*.json ./
RUN npm ci

COPY . .
RUN npm run build

# ── Run website + backend ───────────────────────────────────────────────────
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends nginx gettext-base \
 && rm -rf /var/lib/apt/lists/* \
 && rm -f /etc/nginx/sites-enabled/default \
 && ln -sf /dev/stdout /var/log/nginx/access.log \
 && ln -sf /dev/stderr /var/log/nginx/error.log

WORKDIR /app/backend
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
COPY backend/setup_db.py .

COPY --from=build /app/dist /usr/share/nginx/html
# ${BACKEND_UPSTREAM} is filled in by start.sh when the container starts
COPY nginx.conf /etc/nginx/templates/default.conf.template
ENV BACKEND_UPSTREAM=http://127.0.0.1:8000

COPY start.sh /start.sh
# Strip Windows line endings in case the file was checked out with CRLF
RUN sed -i 's/\r$//' /start.sh && chmod +x /start.sh

EXPOSE 80
CMD ["/start.sh"]
