# One image for every AgentOS Python service; the command picks the service.
# Build: docker build -t agentos:dev .
FROM python:3.13-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1
WORKDIR /app

# Dependencies first for layer caching.
COPY pyproject.toml uv.lock ./
COPY packages/agentos-core/pyproject.toml packages/agentos-core/
COPY packages/agentos-gateway/pyproject.toml packages/agentos-gateway/
COPY packages/agentos-control-plane/pyproject.toml packages/agentos-control-plane/
COPY packages/agentos-sdk/pyproject.toml packages/agentos-sdk/
COPY packages/agentos-tools/pyproject.toml packages/agentos-tools/
RUN for p in core gateway control-plane sdk tools; do \
      mkdir -p packages/agentos-$p/src/agentos_$(echo $p | tr - _) && \
      touch packages/agentos-$p/src/agentos_$(echo $p | tr - _)/__init__.py; done && \
    uv sync --frozen --no-dev --no-install-workspace

COPY packages ./packages
RUN uv sync --frozen --no-dev
COPY policies ./policies
COPY data ./data
COPY migrations ./migrations
COPY alembic.ini ./

RUN useradd --system --uid 10001 --home /app agentos && mkdir -p /app/.outbox && \
    chown agentos /app/.outbox
USER agentos
EXPOSE 8000 8080 9101 9102
CMD ["agentos-gateway"]
