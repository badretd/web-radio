FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client \
    && rm -rf /var/lib/apt/lists/* \
    && addgroup --system radio && adduser --system --ingroup radio radio

COPY pyproject.toml alembic.ini ./
COPY server ./server
COPY player ./player
COPY docker/app-entrypoint.sh /usr/local/bin/app-entrypoint
RUN pip install --no-cache-dir . && chmod +x /usr/local/bin/app-entrypoint \
    && mkdir -p /app/data/audio && chown -R radio:radio /app

USER radio
EXPOSE 8000
ENTRYPOINT ["app-entrypoint"]
