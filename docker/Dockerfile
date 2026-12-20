# Imagen única de Mesa de Servicio (docs/especificacion.md §14). Targets:
#   runtime (por defecto) — producción: Gunicorn, solo dependencias de prod.
#   dev                   — desarrollo: añade pytest, ruff, mypy y Chromium de Playwright.

# --- Construcción ----------------------------------------------------------------------
FROM python:3.12-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# psycopg[binary] trae su propia libpq: no hacen falta compiladores ni libpq-dev.
COPY requirements/ /tmp/requirements/
RUN pip install --require-hashes -r /tmp/requirements/prod.txt

# --- Final liviana ---------------------------------------------------------------------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

# libmagic1 (+ libmagic-mgc): python-magic detecta el tipo real de cada anexo (TKT-05). Solo
# hace falta aquí: python-magic es Python puro (ctypes), builder no compila nada con ella y
# dev hereda de runtime. libpq5: respaldo por si psycopg usa la libpq del sistema.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libmagic1 libpq5 \
    && rm -rf /var/lib/apt/lists/*

# Anexos privados (TKT-05, spec 14.1): fuera de /app y de cualquier raíz web. Se crea con
# dueño app para que el volumen con nombre que se monta aquí herede esos permisos.
RUN groupadd --gid 1000 app \
    && useradd --uid 1000 --gid app --create-home --shell /usr/sbin/nologin app \
    && install -d -o app -g app -m 0750 /var/lib/servicedesk/attachments

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=app:app . /app

USER app
EXPOSE 8000
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000"]

# --- Desarrollo ------------------------------------------------------------------------
FROM runtime AS dev

USER root
COPY requirements/ /tmp/requirements/
RUN pip install --require-hashes -r /tmp/requirements/dev.txt \
    && rm -rf /tmp/requirements
# Chromium for the e2e tests (pytest -m e2e); only in the dev image.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
# libatomic1: needed by the Node runtime bundled with Playwright (missing in the slim image).
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*
USER app
