# syntax=docker/dockerfile:1

FROM python:3.15-slim-bookworm AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uvx /bin/

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.15-slim-bookworm

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin perpustakaan \
    && mkdir -p /data \
    && chown perpustakaan:perpustakaan /data

WORKDIR /app

COPY --from=builder --chown=perpustakaan:perpustakaan /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PERPUSTAKAAN_DB="/data/perpustakaan.db"

USER perpustakaan

EXPOSE 8000
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["/app/.venv/bin/python", "-m", "perpustakaan", "healthcheck"]

ENTRYPOINT ["/app/.venv/bin/python", "-m", "perpustakaan"]
CMD ["--host", "0.0.0.0", "--port", "8000", "--db", "/data/perpustakaan.db"]
