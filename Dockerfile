# Eltmo: one image with the web app, dbt Core and the PostgreSQL, DuckDB, Redshift, BigQuery, Snowflake and Databricks adapters.
#   docker build -t eltmo .
#   docker compose up        (see docker-compose.yml and docs/deploy.md)

FROM node:22-slim AS frontend
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# Reports are rendered by Evidence (MIT). Pinned: a new version is tried out before it ships (docs/reports.md).
FROM evidencedev/serve:0.16.0@sha256:6ecdd424b48a09aec89bedc4df83d3705aecf530749ae1e284bca0fea52d5c5c AS evidence

FROM python:3.13-slim
ARG ELTMO_COMMIT=""
# Drop adapters you don't use for a smaller image: --build-arg DBT_PACKAGES="dbt-core dbt-postgres"
ARG DBT_PACKAGES="dbt-core>=1.10,<2 dbt-postgres>=1.9,<2 dbt-duckdb>=1.9,<2 dbt-redshift>=1.9,<2 dbt-bigquery>=1.9,<2 dbt-snowflake>=1.9,<2 dbt-databricks>=1.9,<2"
# ELTMO_IMAGE_ is only used when the setting itself is not set under any name (app/config.py).
ENV ELTMO_COMMIT=$ELTMO_COMMIT \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ELTMO_IMAGE_DATA_DIR=/data \
    ELTMO_IMAGE_AUTH=on \
    DO_NOT_TRACK=1 \
    DBT_SEND_ANONYMOUS_USAGE_STATS=false \
    RUNTIME__DLTHUB_TELEMETRY=false
# pg_dump must be at least as new as the app database's server (backups, and the backup taken before
# an upgrade, fail otherwise), so the PostgreSQL client comes from the PostgreSQL project's repository.
ARG PG_CLIENT_VERSION=18
RUN apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client ca-certificates tini curl gnupg \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    && . /etc/os-release \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main" > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-${PG_CLIENT_VERSION} \
    && apt-get purge -y --auto-remove gnupg \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 studio \
    && mkdir -p /data && chown studio:studio /data
WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt $DBT_PACKAGES
COPY backend/ backend/
COPY CHANGELOG.md LICENSE NOTICE THIRD_PARTY_LICENSES.md ./
COPY examples/ examples/
COPY --from=frontend /src/dist frontend/dist
COPY --from=evidence /usr/local/bin/evidence /usr/local/bin/evidence
# Starts as root only to fix the ownership of a freshly mounted volume (Railway mounts it root-owned),
# then drops to uid 10001. Kubernetes and compose already start as 10001 and skip the chown.
COPY backend/entrypoint.sh /usr/local/bin/eltmo-entrypoint
RUN chmod 0755 /usr/local/bin/eltmo-entrypoint
# Only for a public demo (docs/public-demo.md): --build-arg ELTMO_PUBLIC_DEMO=on runs the sample project a few times and
# keeps the result in the image. An ordinary image skips this. Railway passes the service's variable of that name.
ARG ELTMO_PUBLIC_DEMO=""
RUN if [ -n "$ELTMO_PUBLIC_DEMO" ]; then \
      install -d -o studio -g studio /app/demo-snapshot \
      && cd backend && HOME=/home/studio ELTMO_PUBLIC_DEMO_SNAPSHOT=/app/demo-snapshot/data \
         setpriv --reuid=10001 --regid=10001 --init-groups python -m app.publicdemo build \
      && rm -rf /tmp/eltmo-public-demo; \
    fi
# /data holds checkouts, workspaces and backups: mount a volume there (compose, Helm and Railway do).
# No VOLUME instruction: some platforms, such as Railway, refuse images that declare one.
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"
WORKDIR /app/backend
# One worker: the job scheduler runs inside the server process.
ENTRYPOINT ["tini", "--", "eltmo-entrypoint"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
