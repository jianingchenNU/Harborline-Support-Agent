# syntax=docker/dockerfile:1
# Build from the repo root: docker build -f apps/console/Dockerfile .
# NODE_IMAGE is the one Node pin of the console: `make console-*` reads it from this line.
ARG NODE_IMAGE=node:26.15.1-bookworm-slim@sha256:91800df00693b328158b9ed5ed77eb28d63afdba500fed37789eed57dc17e214

FROM ${NODE_IMAGE} AS build
ENV NEXT_TELEMETRY_DISABLED=1
WORKDIR /src
# Dependencies first (cached layer), then sources. .npmrc switches install scripts off.
COPY apps/console/package.json apps/console/package-lock.json apps/console/.npmrc ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY apps/console ./
# Where /v1/auth, /v1/tickets and /v1/approvals are forwarded to: scheme://host[:port]. Fixed in the
# build; setting it on the running container changes nothing.
ARG CONSOLE_API_ORIGIN=http://api:8000
RUN CONSOLE_API_ORIGIN="$CONSOLE_API_ORIGIN" npm run build

# `output: standalone` copies .env files it finds into its output. None can be there:
# Dockerfile.dockerignore keeps them out of the build context (CI checks the image).
FROM ${NODE_IMAGE} AS runtime
RUN useradd --system --uid 10001 --no-create-home app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3000
WORKDIR /srv/console
COPY --from=build /src/.next/standalone ./
COPY --from=build /src/.next/static ./.next/static
USER app
EXPOSE 3000
HEALTHCHECK --interval=10s --timeout=3s --retries=10 CMD ["node", "-e", "fetch('http://127.0.0.1:3000/').then((r) => process.exit(r.ok ? 0 : 1), () => process.exit(1))"]
CMD ["node", "server.js"]
