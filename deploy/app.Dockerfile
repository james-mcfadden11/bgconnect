# Production image for the BGConnect app (ADR-008): the FastAPI backend, which also
# serves the built frontend. Build from the repo root so both folders are in context:
#
#   docker build -f deploy/app.Dockerfile --platform linux/amd64 -t bgconnect-app .
#
# Secrets are never baked in: the Droplet's .env is passed at run time.

# --- Stage 1: build the frontend (thrown away after the build) --------------------
FROM node:20-slim AS frontend

WORKDIR /frontend
# No package-lock.json yet, so versions follow the ranges in package.json.
COPY frontend/package.json ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
# "build" runs tsc first, so a type error fails the image build.
RUN npm run build

# --- Stage 2: the image that runs ---------------------------------------------
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STATIC_DIR=/app/static \
    ANNOTATIONS_DB_PATH=/data/annotations.db

WORKDIR /app

COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# .dockerignore keeps .env, *.db, Garmin tokens, tests and the pipeline out.
COPY backend/ ./
COPY --from=frontend /frontend/dist ./static

# Run as a non-root user. /data is where the annotations volume is mounted; an empty
# named volume takes this folder's owner the first time it is used.
RUN useradd --system --no-create-home --uid 10001 app \
    && mkdir -p /data \
    && chown app:app /data
USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"

# One process: the login rate limit is kept in memory (backend/auth.py).
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
