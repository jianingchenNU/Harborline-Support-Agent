# syntax=docker/dockerfile:1
# Build from the repo root: docker build -f services/logistics-mock/Dockerfile .
ARG PYTHON_IMAGE=python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.14@sha256:c27ad011934a5ce853963fef628d402706dac38f6621bf9ccdae416e8fb225e8

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
# Dependencies first (cached layer), then sources.
COPY pyproject.toml uv.lock ./
COPY packages/common/pyproject.toml packages/common/
COPY packages/erp_gateway/pyproject.toml packages/erp_gateway/
COPY services/logistics-mock/pyproject.toml services/logistics-mock/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-workspace --package harborline-logistics-mock
COPY packages/common packages/common
COPY packages/erp_gateway packages/erp_gateway
COPY services/logistics-mock services/logistics-mock
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package harborline-logistics-mock

FROM ${PYTHON_IMAGE} AS runtime
RUN useradd --system --uid 10001 --no-create-home app
COPY --from=build /opt/venv /opt/venv
# Own Alembic env (schema `logistics`); the entrypoint migrates before serving.
WORKDIR /srv/logistics
COPY services/logistics-mock/alembic.ini ./
COPY services/logistics-mock/migrations ./migrations
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1
USER app
EXPOSE 8070
HEALTHCHECK --interval=10s --timeout=3s --start-period=90s --retries=10 CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen(\"http://127.0.0.1:8070/healthz\", timeout=2).status == 200 else 1)"]
# Seed with: docker compose exec logistics-mock python -m logistics_mock.load <dir>
# Migrate, then serve. logistics_mock.migrate retries (30 x 2 s) only while the database is
# unreachable: after a host reboot the Docker daemon restarts containers in arbitrary order
# (compose `depends_on` is not applied), so Postgres may not resolve or accept connections yet.
# Any other migration error (bad password, unknown database, broken revision) fails at once
# with the real message instead of crashing into the restart loop.
CMD ["sh", "-c", "python -m logistics_mock.migrate && exec uvicorn logistics_mock.asgi:app --host 0.0.0.0 --port 8070"]
