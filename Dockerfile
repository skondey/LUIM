# DDI-Ai API / worker image (task 35.2)
# Build:  docker build -t ddi-ai:latest .
# Run:    docker run -p 8080:8080 --env-file .env.production ddi-ai:latest
# Worker: same image, command: celery -A ddi_ai.workers.celery_app worker --loglevel=INFO

# ---------- build stage: compile wheels into a virtualenv ----------
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential \
 && rm -rf /var/lib/apt/lists/*

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /build
COPY requirements.txt requirements-prod.txt ./
RUN pip install -r requirements-prod.txt

# pyproject reads all three requirement files (dynamic deps), so they must exist here.
COPY pyproject.toml README.md requirements-dev.txt requirements-voice.txt ./
COPY ddi_ai ./ddi_ai
RUN pip install --no-deps .

# ---------- docker CLI only (sandboxes talk to a Docker daemon; no daemon in this image) ----------
# Pinned to a specific version, not the floating major tag (scripts/check_pins.py; Req 23.6).
FROM docker:27.5.1-cli AS dockercli

# ---------- runtime stage ----------
FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH" \
    DDI_PROFILE=prod \
    STORAGE_BACKEND=local \
    STORAGE_PATH=/app/storage \
    PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates tini \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 ddi \
 && useradd --system --uid 10001 --gid 10001 --home-dir /app --shell /usr/sbin/nologin ddi

COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=10001:10001 alembic.ini gunicorn.conf.py ./
COPY --chown=10001:10001 migrations ./migrations
COPY --chown=10001:10001 config ./config
COPY --chown=10001:10001 assets ./assets
COPY --chown=10001:10001 ddi_ai ./ddi_ai

RUN mkdir -p /app/storage /tmp/prometheus && chown -R 10001:10001 /app/storage /tmp/prometheus

USER 10001:10001
EXPOSE 8080
VOLUME ["/app/storage"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4).status == 200 else 1)"

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["gunicorn", "-c", "gunicorn.conf.py", "-k", "uvicorn.workers.UvicornWorker", "ddi_ai.api.app:app"]
