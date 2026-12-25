FROM python:3.12-slim-bookworm AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

RUN python -m venv /opt/venv

COPY pyproject.toml README.md ./
COPY src ./src

RUN /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install ".[api,kafka,migrations]"

FROM python:3.12-slim-bookworm AS runtime

RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

USER 10001:10001

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["ai-eval-platform-health", "--runtime", "api"]

CMD ["ai-eval-platform-api"]
