# ARPA_Pro application image.
#
# Pinned to a specific Python minor version on purpose: a clinical service
# should not change interpreter under you on a rebuild.
FROM python:3.13-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# libpq for psycopg, curl for the container healthcheck.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libpq5 curl \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Never run as root.
RUN useradd --system --create-home --uid 10001 arpa \
 && chown -R arpa:arpa /app
USER arpa

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8000/health || exit 1

# Workers: start small. Each worker holds its own connection pool, so total
# connections = workers x ARPA_DB_POOL_MAX. Size them against the database's
# own max_connections before raising either.
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2", "--no-access-log"]
