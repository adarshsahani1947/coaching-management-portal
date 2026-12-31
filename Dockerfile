FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AS_ENV=production \
    SKIP_STARTUP_MIGRATIONS=1 \
    PORT=8000

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libjpeg62-turbo zlib1g curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/
RUN pip install --no-cache-dir -r requirements.txt gunicorn

COPY . /app/

RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /app/storage/logs /app/storage/private_docs /app/storage/private_photos /app/storage/exam_media /app/storage/office_receipts /app/storage/backups \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:${PORT}/readyz || exit 1

CMD ["sh", "-c", "python3 scripts/migrate_db.py && exec gunicorn -c gunicorn.conf.py wsgi:application"]
