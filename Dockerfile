# One image for every Interlock Python service; the command picks the service.
# Build: docker build -t interlock:dev .
FROM python:3.13-slim AS base
# Debian security fixes newer than the base image, then no pip: uv installs everything.
# pip ships vendored copies of urllib3, msgpack and setuptools, with an SBOM listing them
# (pip/_vendor/bom.cdx.json), so image scanners flag them even though nothing imports them.
RUN apt-get update && apt-get upgrade -y --no-install-recommends && \
    rm -rf /var/lib/apt/lists/* && \
    python -m pip uninstall -y --root-user-action=ignore pip && \
    rm -f /usr/local/bin/pip /usr/local/bin/pip3* && \
    find /usr/local/lib -path '*/ensurepip/_bundled' -prune -exec rm -rf {} +
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
# UV_NO_CACHE: no uv download cache left in the image (smaller, nothing third-party to scan twice).
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv UV_NO_CACHE=1 \
    PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1
WORKDIR /app

# Dependencies first for layer caching.
COPY pyproject.toml uv.lock ./
COPY packages/interlock-core/pyproject.toml packages/interlock-core/
COPY packages/interlock-gateway/pyproject.toml packages/interlock-gateway/
COPY packages/interlock-control-plane/pyproject.toml packages/interlock-control-plane/
COPY packages/interlock-sdk/pyproject.toml packages/interlock-sdk/
COPY packages/interlock-tools/pyproject.toml packages/interlock-tools/
COPY packages/interlock-agents/pyproject.toml packages/interlock-agents/
RUN for p in core gateway control-plane sdk tools agents; do \
      mkdir -p packages/interlock-$p/src/interlock_$(echo $p | tr - _) && \
      touch packages/interlock-$p/src/interlock_$(echo $p | tr - _)/__init__.py; done && \
    uv sync --frozen --no-dev --no-default-groups --no-install-workspace

COPY packages ./packages
RUN uv sync --frozen --no-dev --no-default-groups
COPY policies ./policies
COPY data ./data
COPY migrations ./migrations
COPY alembic.ini ./

RUN useradd --system --uid 10001 --home /app interlock && mkdir -p /app/.outbox /app/.anchors /app/.notifications && \
    chown interlock /app/.outbox /app/.anchors /app/.notifications

# Example outside workloads (docs/workloads.md): their own tool servers and agents on top
# of the runtime packages. Build with --target workloads; the runtime image never has them.
FROM base AS workloads
USER root
COPY workloads ./workloads
RUN uv sync --frozen --no-dev --no-default-groups --group workloads
USER 10001
CMD ["bids-server"]

# The runtime image (default target).
FROM base AS runtime
USER 10001
EXPOSE 8000 8080 9101 9102 9103 9104 9105
CMD ["interlock-gateway"]
