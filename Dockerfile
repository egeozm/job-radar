# Job Radar as a Google Cloud Run job (see deploy/README section in README.md).
FROM python:3.12-slim-bookworm

# DejaVu: Unicode font for the PDF cover letters (ğ, ş, ı ...).
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy JOB_RADAR_HOME=/app PYTHONUNBUFFERED=1

# Dependencies first (cached layer), then the code.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY config ./config
COPY deploy/run.sh ./deploy/run.sh
RUN uv sync --frozen --no-dev && mkdir -p data out profile

ENTRYPOINT ["/app/deploy/run.sh"]
