# DeClankify intake. Tag verified on Docker Hub 2026-11-24 (python:3.13.18-slim-trixie).
FROM python:3.13.18-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv/intake
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && useradd --uid 10002 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin intake
COPY app/ app/

USER 10002
ENV DATA_DIR=/data \
    TMPDIR=/data/.staging/spool
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"]
# Exactly ONE worker: the rate limiter and the status lock are in-process.
# The shell wrapper only makes sure the spool dir (TMPDIR, on the data mount, outside every
# bucket dir) exists, so large uploads spool to disk instead of RAM.
CMD ["sh", "-c", "mkdir -p \"$TMPDIR\" && exec uvicorn --factory app.main:create_app --host 0.0.0.0 --port 8000 --workers 1 --no-server-header"]
