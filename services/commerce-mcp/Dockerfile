# syntax=docker/dockerfile:1
# Build from the repo root: docker build -f services/commerce-mcp/Dockerfile .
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
COPY packages/policy/pyproject.toml packages/policy/
COPY services/commerce-mcp/pyproject.toml services/commerce-mcp/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-workspace --package harborline-commerce-mcp
COPY packages/common packages/common
COPY packages/erp_gateway packages/erp_gateway
COPY packages/policy packages/policy
COPY services/commerce-mcp services/commerce-mcp
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package harborline-commerce-mcp

FROM ${PYTHON_IMAGE} AS runtime
RUN useradd --system --uid 10001 --no-create-home app
COPY --from=build /opt/venv /opt/venv
# No migrations in the image: they run as the schema owner `mcp` (make migrate, from the host);
# this service connects only as the runtime role `mcp_app` and refuses to serve as the owner.
# No secrets either: the service token and DSN come from the environment, the public JWKS
# (and, with ERP_ADAPTER=fake, the JSONL seed) from read-only bind mounts.
WORKDIR /srv/commerce-mcp
# PYTHONDONTWRITEBYTECODE: bytecode is compiled at build (UV_COMPILE_BYTECODE); at runtime the
# service writes nothing into image directories, so the dev compose host uid (M5.2a) works.
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER app
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=60s --retries=10 CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen(\"http://127.0.0.1:8080/healthz\", timeout=2).status == 200 else 1)"]
CMD ["uvicorn", "commerce_mcp.asgi:app", "--host", "0.0.0.0", "--port", "8080"]
