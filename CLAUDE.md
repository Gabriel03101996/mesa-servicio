# Mesa de Servicio — instrucciones para Claude Code

Aplicación web de mesa de servicio (service desk) en Django para una empresa colombiana
que da soporte a entidades públicas. La especificación completa está en
`docs/especificacion.md`; ante cualquier duda, esa especificación manda. Cita la sección
(por ejemplo "ver 10.3") cuando tomes una decisión basada en ella.

## Stack (no cambiar sin un ADR en docs/adr/)

- Python 3.12, Django 5.2 LTS, PostgreSQL 16, Redis 7, Celery 5 + django-celery-beat
- Plantillas Django + Bootstrap 5.3 + htmx 2 + Alpine.js 3 (servidos desde static/vendor, sin CDN)
- Correo: IMAP con imap-tools (entrada) y SMTP con TLS (salida). No hay Microsoft Graph.
- Seguridad: django-otp, django-axes, django-csp, nh3, python-magic, ClamAV (clamd)
- Auditoría: django-simple-history + modelo propio core.AuditEvent
- Configuración: django-environ. Nunca secretos en el código.
- Todo corre en contenedores Linux (docker compose). En Windows se usa WSL2.

## Estructura

```
config/settings/{base,dev,test,prod}.py   config/urls.py   config/celery.py
apps/core  apps/accounts  apps/catalog  apps/tickets  apps/mailintake  apps/staff
apps/contracts  apps/agenda  apps/tasks  apps/reports  apps/dashboard
templates/  static/  tests/e2e/  docs/  docker/
```

Cada app: models.py, services.py (escrituras), selectors.py (lecturas), forms.py,
views.py, urls.py, tasks.py, admin.py, tests/.

## Reglas de arquitectura (sección 7.3)

1. Vistas delgadas: validan, llaman un servicio y renderizan. Sin reglas de negocio en
   vistas, plantillas ni señales.
2. Los servicios que escriben usan `transaction.atomic` y encolan tareas Celery con
   `transaction.on_commit`.
3. Las transiciones de estado del ticket viven solo en `apps/tickets/workflow.py`.
4. Dependencias en una dirección: core ← catalog ← accounts, staff, contracts ←
   tickets, tasks, agenda ← mailintake, reports, dashboard.
5. Permisos solo a través de `apps/core/permissions.py`.
6. `USE_TZ = True`; se guarda en UTC y se muestra en America/Bogota.
7. Las tareas Celery reciben IDs, no objetos, y son idempotentes.

## Convenciones de código

- Código, nombres de modelos, campos, funciones y commits técnicos en inglés.
- Todo texto visible para el usuario en español de Colombia, marcado con gettext.
- Formato y lint con ruff; tipos con mypy + django-stubs. El código nuevo lleva anotaciones.
- Nada se borra físicamente en modelos de negocio: se desactiva.
- Restricciones de negocio también en base de datos (UniqueConstraint, CheckConstraint).
- Errores de negocio con las excepciones de `apps/core/exceptions.py` (sección 12.1).
- Nunca registrar en logs contraseñas, tokens, contenido de anexos ni cuerpos de correo.

## Pruebas

- pytest + pytest-django + factory_boy + time-machine, contra PostgreSQL real (no SQLite).
- Cada prueba de un requisito lleva su ID en el nombre o docstring,
  por ejemplo `test_usr01_duplicate_email_is_rejected`.
- Cobertura mínima: 85 % en dominio y servicios, 75 % global.
- Comando: `docker compose run --rm web pytest`

## Forma de trabajo

- Trabaja una tarea del sprint a la vez (T01, T02…). Antes de escribir código, resume en
  pocas líneas qué vas a hacer y qué archivos tocarás.
- Al terminar: ejecuta ruff, mypy y pytest, y muestra el resultado.
- No agregues dependencias, módulos ni funciones fuera de la tarea sin preguntar.
- Si la especificación es ambigua o contradictoria, detente y pregunta.
- Mensajes de commit: `tipo(ID): descripción`, por ejemplo `feat(FND-03): custom user model`.
- No hagas commits ni push: el desarrollador los hace después de verificar la tarea.
- No ejecutes migrate en la base de desarrollo sin mostrarme antes la migración.
- En la terminal de Claude code me aparezca la explicación en español
- Si una tarea cambia requirements/ o el Dockerfile, dilo explícitamente
  al final del plan y de la tarea: "Requiere reconstruir la imagen:
  docker compose up -d --build". Si crea o cambia tareas periódicas,
  agrega: "Requiere ejecutar bootstrap".