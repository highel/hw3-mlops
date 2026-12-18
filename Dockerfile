# syntax=docker/dockerfile:1
# Образ агента и домена. Зависимости фиксированы uv.lock; uv той же версии, что в проекте.
FROM ghcr.io/astral-sh/uv:0.12.18 AS uv

FROM python:3.12.8-slim-bookworm AS base
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 NIMBUS_ROOT=/app
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project

FROM base AS app
COPY nimbus ./nimbus
COPY conf ./conf
COPY prompts ./prompts
COPY data ./data
COPY tools ./tools
COPY README.md ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev
ARG GIT_SHA=nogit
ENV GIT_SHA=$GIT_SHA
EXPOSE 8000

# Контрактные тесты: те же исходники + dev-зависимости (pytest)
FROM app AS test
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked
COPY tests ./tests
CMD ["pytest", "-q"]

FROM app AS runtime
ENV HF_HOME=/models
RUN mkdir -p /models && chmod 1777 /models
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --group embeddings
