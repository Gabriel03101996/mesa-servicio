# Imagen única de Mesa de Servicio (docs/especificacion.md §14). Targets:
#   runtime (por defecto) — producción: Gunicorn, solo dependencias de prod.
#   dev                   — desarrollo: añade pytest, ruff y mypy.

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

# libmagic1: lo usará python-magic (TKT-05). libpq5: respaldo por si psycopg usa la libpq del sistema.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libmagic1 libpq5 \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 1000 app \
    && useradd --uid 1000 --gid app --create-home --shell /usr/sbin/nologin app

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
USER app
