# syntax=docker/dockerfile:1
# Build from the repo root: docker build -f apps/api/Dockerfile .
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
COPY packages/agent/pyproject.toml packages/agent/
COPY packages/guards/pyproject.toml packages/guards/
COPY packages/policy/pyproject.toml packages/policy/
COPY packages/rag/pyproject.toml packages/rag/
COPY apps/api/pyproject.toml apps/api/
COPY apps/worker/pyproject.toml apps/worker/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-workspace --package harborline-api
COPY packages/common packages/common
# M6.2b: the output guard's code checks (guards) and the advisory Haiku check of an approver's
# text (agent: model router, guard prompt) run in the api
COPY packages/agent packages/agent
COPY packages/guards packages/guards
COPY packages/policy packages/policy
COPY packages/rag packages/rag
COPY apps/api apps/api
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package harborline-api

FROM ${PYTHON_IMAGE} AS runtime
RUN useradd --system --uid 10001 --no-create-home app
COPY --from=build /opt/venv /opt/venv
# No secrets in the image: the approval signing key comes from a read-only single-file bind
# mount. PYTHONDONTWRITEBYTECODE: bytecode is compiled at build (UV_COMPILE_BYTECODE); at runtime
# the api writes nothing into image directories, so the dev compose host uid (M5.4d) works.
WORKDIR /srv/api
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER app
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=10 CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen(\"http://127.0.0.1:8000/healthz\", timeout=2).status == 200 else 1)"]
CMD ["uvicorn", "api.asgi:app", "--host", "0.0.0.0", "--port", "8000"]
