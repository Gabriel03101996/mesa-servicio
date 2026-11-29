# Mesa de Servicio

Aplicación web de mesa de servicio (Django 5.2, PostgreSQL 16, Redis 7). La especificación
está en `docs/especificacion.md` y las reglas de trabajo en `CLAUDE.md`.

## Entorno de desarrollo

Todo corre en contenedores Linux. En Windows usa Docker Desktop con WSL2 y trabaja desde
una terminal de WSL (el código dentro del sistema de archivos de WSL, no en `/mnt/c`).

### Levantar el entorno

1. Crea tu archivo de entorno (nunca se versiona):

   ```bash
   cp .env.example .env
   ```

2. Completa en `.env` los valores vacíos o `CHANGE_ME`:

   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(64))"   # SECRET_KEY
   python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"  # FIELD_ENCRYPTION_KEY
   ```

   La contraseña de PostgreSQL debe ser la misma en `POSTGRES_PASSWORD` y en `DATABASE_URL`.

3. Construye y levanta los servicios:

   ```bash
   docker compose up --build
   ```

   La aplicación queda en <http://localhost:8000>. El código está montado en el contenedor,
   así que los cambios recargan el servidor automáticamente.

### Servicios

| Servicio | Imagen | Notas |
| --- | --- | --- |
| `web` | build local (`docker/Dockerfile`, target `dev`) | `runserver`; espera a que `db` y `redis` estén sanos |
| `worker` | build local (target `dev`) | Celery; escucha las colas `mail`, `default` y `reports` |
| `beat` | build local (target `dev`) | Celery beat, una sola instancia; scheduler de base de datos (django-celery-beat) |
| `db` | postgres:16 | volumen `pgdata`, healthcheck con `pg_isready` |
| `redis` | redis:7 | volumen `redisdata` (AOF), healthcheck con `redis-cli ping` |
| `clamav` | clamav/clamav:1.4 | volumen `clamdata` para las firmas; la primera vez tarda unos minutos en descargarlas |

> **Migraciones:** todavía no ejecutes `migrate`. El modelo de usuario personalizado se crea
> en T09 y migrar antes dejaría la base en un estado que obliga a recrearla.

### Comandos útiles

```bash
docker compose run --rm web pytest        # pruebas (PostgreSQL real)
docker compose run --rm web ruff check .  # lint
docker compose run --rm web ruff format --check .
docker compose run --rm web mypy          # tipos
docker compose logs -f web                # logs
docker compose down                       # detener (conserva los volúmenes)
docker compose down -v                    # detener y borrar bases, Redis y firmas
```

### Imagen de producción

`docker/Dockerfile` es multietapa. El target por defecto (`runtime`) es la imagen liviana de
producción: usuario sin privilegios y Gunicorn como comando. El target `dev` solo añade las
herramientas de prueba, lint y tipos.

```bash
docker build -f docker/Dockerfile -t servicedesk .
```
