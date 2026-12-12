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
   python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"  # BLIND_INDEX_KEY (otra distinta)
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
| `mailpit` | axllent/mailpit:v1.34.1 | solo desarrollo: recibe el correo saliente por SMTP en el puerto 1025 y lo muestra en <http://localhost:8025> |
| `clamav` | clamav/clamav:1.4 | volumen `clamdata` para las firmas; la primera vez tarda unos minutos en descargarlas |

### Correo en desarrollo

Con `EMAIL_URL=smtp://mailpit:1025` (valor de `.env.example`) todo correo que envía la
aplicación (por ejemplo, el enlace de activación de un usuario nuevo) queda en Mailpit y no
sale a Internet. Ábrelo en <http://localhost:8025>. Los correos los envía el `worker` de
Celery (cola `mail`), así que debe estar arriba. La prueba e2e del flujo de activación lee
el correo con la API de Mailpit (`docker compose run --rm web pytest -m e2e`).

### Carga inicial

Después de aplicar las migraciones, ejecuta `bootstrap`:

```bash
docker compose run --rm web python manage.py migrate
docker compose run --rm web python manage.py bootstrap
```

`bootstrap` crea los cinco roles con sus permisos, los calendarios y los festivos de Colombia
del año actual y el siguiente, la matriz de prioridad, la «Política por defecto» con sus metas
de SLA, los códigos de cierre y la tarea periódica de festivos. Es idempotente: solo crea lo
que falta y no modifica lo que el Administrador haya ajustado, así que se puede repetir
después de cada despliegue. `--dry-run` muestra lo que crearía sin guardar nada. Termina con
código 1 si la configuración ITIL queda incompleta; `check_itil` hace solo esa revisión.

### Comandos útiles

```bash
docker compose run --rm web python manage.py bootstrap   # carga inicial (idempotente)
docker compose run --rm web python manage.py check_itil  # revisa la configuración ITIL
# desbloquea una cuenta bloqueada por 5 intentos fallidos (USR-04); correo en minúsculas
docker compose run --rm web python manage.py axes_reset_username <correo>
# borra la verificación en dos pasos (MFA) de un usuario; ver «MFA de emergencia» (USR-04)
docker compose run --rm web python manage.py reset_mfa <correo>
docker compose run --rm web pytest        # pruebas (PostgreSQL real)
docker compose run --rm web ruff check .  # lint
docker compose run --rm web ruff format --check .
docker compose run --rm web mypy          # tipos
docker compose logs -f web                # logs
docker compose down                       # detener (conserva los volúmenes)
docker compose down -v                    # detener y borrar bases, Redis y firmas
```

### Revisión antes de subir (hook pre-push)

El repositorio trae un hook `pre-push` en `.githooks/`. Actívalo **una vez por clon**:

```bash
git config core.hooksPath .githooks
```

Desde entonces, cada `git push` ejecuta en un solo contenedor `web` las mismas revisiones de
la CI (13.3): `ruff check`, `ruff format --check`, `mypy apps config`, `bandit` (hallazgos
altos) y `pytest` con cobertura (sin las pruebas e2e). Tarda **≈ 1–2 minutos**. Si alguna
falla, muestra cuál y no sube nada. Requiere Docker en marcha y el archivo `.env`; si Docker
no está disponible, el push se bloquea con un mensaje.

`git push --no-verify` salta el hook: úsalo **solo en emergencias**. La CI vuelve a revisar
todo de todas formas.

### Verificación en dos pasos (MFA)

Administrador, Coordinador y los superusuarios deben configurar una aplicación de
autenticación (TOTP) la primera vez que ingresan y escribir un código de 6 dígitos (o uno de
sus 10 códigos de respaldo, de un solo uso) en cada ingreso. Los códigos equivocados cuentan
para el bloqueo de 5 intentos y 15 minutos. El panel `/admin/` exige el segundo factor cuando
`ADMIN_REQUIRE_OTP` es `True` (producción); en desarrollo está en `False`.

Si alguien pierde el teléfono y los códigos de respaldo, un Administrador usa
**Restablecer MFA** en la ficha del usuario. Nadie puede restablecer el suyo desde la
aplicación, ni el de un superusuario.

#### MFA de emergencia

Cuando no hay otro Administrador que pueda hacerlo (por ejemplo, el único Administrador perdió
su teléfono) o el usuario es un superusuario, alguien con acceso al servidor ejecuta:

```bash
docker compose run --rm web python manage.py reset_mfa <correo>
```

Borra la aplicación de autenticación y los códigos de respaldo del usuario; al ingresar
deberá configurarlos de nuevo. Queda en la bitácora de auditoría como «Restablecimiento de
MFA» sin actor y con origen `command`.

### Imagen de producción

`docker/Dockerfile` es multietapa. El target por defecto (`runtime`) es la imagen liviana de
producción: usuario sin privilegios y Gunicorn como comando. El target `dev` solo añade las
herramientas de prueba, lint y tipos.

```bash
docker build -f docker/Dockerfile -t servicedesk .
```

#### Despliegue en pruebas y producción

La CI publica una imagen en `ghcr.io` por cada commit de `main`, con dos etiquetas: el hash
completo del commit y `main`.

- En pruebas y producción se despliega **siempre por la etiqueta del hash del commit**, por
  ejemplo `ghcr.io/<organizacion>/<repositorio>:<hash-completo>`, nunca por `main`.
- `main` es solo un atajo: si dos commits seguidos se construyen en paralelo, puede quedar
  apuntando a la imagen anterior hasta el siguiente push.
- Usar el hash permite saber exactamente qué commit corre en cada ambiente y volver a la
  imagen anterior con su hash si algo falla (ver 14.3, paso 7). La imagen desplegada en
  producción debe ser la misma, con el mismo hash, que se validó en pruebas (14.3, paso 1).
