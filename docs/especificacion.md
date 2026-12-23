# Especificación funcional y técnica — Service Desk web en Django

Nov 11, 2026 · @SOPORTE

## 1. Introducción y alcance

El sistema **Mesa de Servicio** es una aplicación web Django que reúne en un solo lugar los tickets, el correo de soporte, el personal, los contratos, la agenda, las tareas y los indicadores del equipo que atiende entidades públicas. Este documento es la referencia para construirla, probarla y desplegarla en producción; cada requisito tiene un identificador para trazarlo hasta su prueba.

### 1.1 Alcance (nueve módulos solicitados)

| Código | Módulo | Resultado esperado |
| --- | --- | --- |
| USR | Administración de usuarios | Alta, edición, desactivación y roles |
| TKT | Gestión de tickets | Crear, asignar, seguir y cerrar tickets con anexos |
| MAIL | Integración con correo | Ticket automático desde correo entrante, con anexos |
| PER | Gestión de personal | Registro y consulta del personal de soporte |
| CON | Registro de contratos | Alta y seguimiento de contratos de la operación |
| AGE | Agenda | Calendario de hitos y vencimientos |
| TAR | TO-DO de tareas | Tareas con porcentaje de avance hasta su cierre |
| REP | Reportes | Informes exportables (Excel, PDF, CSV) |
| DSH | Dashboard | Indicadores clave de la operación |

### 1.2 Componentes de soporte incluidos (y por qué)

No son módulos nuevos; son piezas mínimas sin las cuales los nueve módulos no cumplen su objetivo en producción:

- **Catálogo de entidades cliente** (tabla dentro de CON): tickets y contratos deben asociarse a la entidad pública atendida para medir SLA y reportar por cliente.
- **Configuración ITIL** (categorías, matriz de prioridad, calendarios de SLA, festivos): sin ella no hay categorización ni prioridades, que el requerimiento exige.
- **Notificaciones por correo saliente** (parte de MAIL): el solicitante que escribe por correo necesita acuse y respuestas por el mismo canal.
- **Bitácora de auditoría**: obligatoria para operar en producción con entidades públicas y para cumplir la Ley 1581 de 2012.

### 1.3 Fuera de alcance

Base de conocimiento, CMDB, gestión de cambios y de problemas, portal de autoservicio público, chat en línea, aplicación móvil nativa, facturación e integración con ERP. Quedan como evolución futura; el modelo de datos no las bloquea.

### 1.4 Glosario

| Término | Definición en este sistema |
| --- | --- |
| Incidente | Interrupción no planificada o degradación de un servicio (ITIL 4) |
| Solicitud de servicio | Pedido de un usuario por algo ya previsto: acceso, información, cambio estándar |
| Impacto | Alcance del efecto: cuántos usuarios o servicios quedan afectados |
| Urgencia | Qué tan rápido el negocio necesita la solución |
| Prioridad | Resultado de la matriz impacto × urgencia (P1 a P4) |
| SLA | Tiempos objetivo de primera respuesta y de resolución, medidos en horario hábil |
| Solicitante | Persona de la entidad que reporta; puede o no tener cuenta en el sistema |
| Agente | Usuario de soporte que atiende tickets |
| Entidad | Organización pública cliente |
| % de avance | Porcentaje completado de una tarea según la regla de la sección 2.6 |

### 1.5 Supuestos

1. Despliegue en servidores Windows, Linux propios o nube privada, con PostgreSQL 16. En servidores Windows la aplicación corre en contenedores Linux (ver 14.1).
2. El buzón de soporte está en un servidor IMAP (confirmado).
3. Interfaz en español; zona horaria America/Bogota; festivos de Colombia para el cálculo de SLA.
4. Volumen de diseño: hasta 200 usuarios internos concurrentes y 5.000 tickets nuevos al mes para empezar.

## 2. Marco ITIL 4 y PMI/PMBOK aplicado

Los tickets siguen las prácticas ITIL 4 de gestión de incidentes y de atención de solicitudes, con prioridad calculada por matriz y SLA medido en horas hábiles; las tareas siguen el control de cronograma de PMBOK con avance objetivo y línea base. Todos los valores de esta sección son configurables desde el panel de administración y vienen precargados con lo indicado aquí.

### 2.1 Tipos de ticket

| Tipo | Cuándo se usa | Diferencia en el flujo |
| --- | --- | --- |
| Incidente | Algo que funcionaba dejó de funcionar o se degradó | Prioridad por matriz; puede escalar a nivel 2 y 3 |
| Solicitud de servicio | Pedido previsto en el catálogo (acceso, reporte, ajuste de datos) | Prioridad por defecto de la categoría; puede requerir aprobación del coordinador |

Un agente puede reclasificar el tipo antes de resolver; el cambio queda en la bitácora y reinicia el cálculo de SLA solo si cambia la prioridad.

### 2.2 Categorización

Tres niveles: **Servicio → Categoría → Subcategoría** (ejemplo: Sistema de Nómina → Liquidación → Error de cálculo). Cada subcategoría define tipo de ticket sugerido, grupo de soporte por defecto y prioridad por defecto para solicitudes. La categoría es obligatoria para pasar a Resuelto, no para crear el ticket: los tickets que llegan por correo nacen sin categoría y el agente la asigna en el triaje.

### 2.3 Matriz de prioridad (impacto × urgencia)

| Impacto \\ Urgencia | Alta | Media | Baja |
| --- | --- | --- | --- |
| Alto (entidad completa o servicio crítico) | P1 Crítica | P2 Alta | P3 Media |
| Medio (un área o grupo de usuarios) | P2 Alta | P3 Media | P4 Baja |
| Bajo (un usuario) | P3 Media | P4 Baja | P4 Baja |

### 2.4 Objetivos de SLA por defecto

| Prioridad | Primera respuesta | Resolución | Calendario |
| --- | --- | --- | --- |
| P1 Crítica | 30 min | 4 h | 24×7 |
| P2 Alta | 1 h | 8 h hábiles | Hábil |
| P3 Media | 4 h hábiles | 24 h hábiles | Hábil |
| P4 Baja | 8 h hábiles | 40 h hábiles | Hábil |

Horario hábil por defecto: lunes a viernes, 7:00 a 17:00, sin festivos de Colombia. Un contrato puede sobrescribir estos valores con los pactados con la entidad; si existe, prevalece el SLA del contrato vigente. El reloj se pausa en el estado En espera y se reanuda al salir de él. Alertas: al 75 % del tiempo consumido se notifica al agente; al 100 % se marca **incumplido** y se notifica al coordinador (escalamiento jerárquico).

### 2.5 Ciclo de vida del ticket

Siete estados: Nuevo, Asignado, En progreso, En espera, Resuelto, Cerrado y Cancelado. Reglas que el sistema hace cumplir:

&#91;embedded content: ciclo de vida del ticket · 7 estados\]

Cerrado y Cancelado son finales. Cualquier estado abierto puede pasar a Cancelado con motivo; el dibujo muestra solo las salidas desde Nuevo y Asignado, que son las habituales.

1. Resuelto exige categoría, código de cierre y nota de solución visible para el solicitante.
2. Desde Resuelto, el ticket pasa solo a Cerrado a los 3 días hábiles sin respuesta; si el solicitante responde dentro de ese plazo, se reabre a En progreso y el SLA de resolución se reanuda.
3. Cerrado es final: una respuesta posterior crea un ticket nuevo vinculado al anterior.
4. Cancelado aplica a duplicados o solicitudes improcedentes y exige motivo.
5. El escalamiento funcional (nivel 1 → 2 → 3) cambia el grupo asignado. Si se escala a un agente del grupo de destino, el ticket conserva su estado (un ticket Nuevo pasa a Asignado); si se escala solo al grupo, vuelve a Nuevo en la cola de ese grupo. Escalar nunca reinicia el SLA ni sus avisos. Las transiciones Asignado, En progreso o En espera → Nuevo (devolver a la cola) solo las usan la asignación, el escalamiento y la liberación de tickets de un usuario desactivado (USR-03); al salir de En espera se cierra la pausa del SLA.

### 2.6 Seguimiento de tareas con criterios PMI/PMBOK

Las tareas del módulo TO-DO se controlan como actividades de cronograma: tienen responsable, fecha de inicio, fecha fin de **línea base** y fecha fin vigente. Cambiar la fecha fin vigente exige justificación (control integrado de cambios simplificado) y la línea base no se modifica.

El porcentaje de avance se calcula de forma objetiva para evitar estimaciones subjetivas:

- **Con lista de verificación**: avance = suma de pesos de ítems completados ÷ suma de pesos de todos los ítems × 100. Peso por defecto 1.
- **Sin lista**: el responsable reporta en pasos fijos de 0, 25, 50, 75 y 100 % (regla de hitos ponderados).
- La tarea solo llega a 100 % al cerrarse; cerrarla registra fecha real de fin y una nota opcional de lecciones aprendidas.

Avance planificado = días transcurridos ÷ días totales entre inicio y fin de línea base × 100. El índice de desempeño del cronograma es SPI = avance real ÷ avance planificado, y alimenta el semáforo:

| Semáforo | Condición |
| --- | --- |
| Verde | SPI ≥ 0,95 o tarea cerrada a tiempo |
| Amarillo | 0,80 ≤ SPI < 0,95 |
| Rojo | SPI < 0,80 o fecha fin vigente vencida sin cerrar |

El avance de una tarea padre es el promedio de sus subtareas ponderado por días de duración planificada.

## 3. Roles y permisos

Cinco roles fijos, implementados como grupos de Django con permisos de modelo más reglas de objeto (por entidad y por asignación). Un usuario tiene un solo rol; los permisos no se asignan a personas individuales para mantener la matriz auditable.

| Rol | Para quién | Visibilidad de tickets |
| --- | --- | --- |
| Administrador | Responsable de la plataforma | Todos |
| Coordinador | Líder de la mesa de servicio | Todos |
| Agente | Personal de soporte N1, N2, N3 | Los de sus grupos de soporte |
| Solicitante | Funcionario de la entidad con cuenta | Solo los suyos y los de su entidad si se marca "ver los de mi entidad" |
| Consulta | Supervisor de contrato, auditor | Lectura de los de las entidades asignadas |

Leyenda: **C** crear, **L** leer, **E** editar, **D** desactivar o eliminar lógico, **X** exportar, **—** sin acceso.

| Módulo | Administrador | Coordinador | Agente | Solicitante | Consulta |
| --- | --- | --- | --- | --- | --- |
| USR Usuarios y roles | C L E D | L | — | — | — |
| TKT Tickets | C L E D X | C L E D X | C L E | C L (propios) | L |
| TKT Reasignar a otro grupo | Sí | Sí | Solo escalar | — | — |
| MAIL Configurar buzones | C L E D | L | — | — | — |
| MAIL Bandeja de rechazados | L E | L E | — | — | — |
| PER Personal | C L E D | C L E | L | — | — |
| CON Contratos y entidades | C L E D X | C L E X | L | — | L X |
| AGE Agenda | C L E D | C L E D | C L E (propios) | — | L |
| TAR Tareas | C L E D | C L E D | C L E (asignadas) | — | L |
| REP Reportes | L X | L X | L (propios) | — | L X |
| DSH Dashboard | L | L | L (vista personal) | — | L |
| Configuración ITIL | C L E D | L E | — | — | — |
| Bitácora de auditoría | L X | L | — | — | — |

Reglas adicionales: nadie elimina físicamente tickets, contratos ni usuarios (solo desactivación); un usuario no puede cambiar su propio rol; el último Administrador activo no puede desactivarse.

## 4. Requisitos funcionales

Cada requisito tiene un ID único que debe aparecer en el nombre o docstring de su prueba automatizada (sección 13). Un requisito está terminado cuando cumple su criterio de aceptación y la prueba pasa en CI.

### 4.1 USR — Administración de usuarios

| ID | Requisito | Criterio de aceptación |
| --- | --- | --- |
| USR-01 | Crear usuario con correo, nombre, rol, entidad (Solicitante y Consulta) y grupos de soporte (Agente) | Correo único sin distinguir mayúsculas; se envía enlace de activación válido 48 h; correo repetido muestra "Ya existe un usuario con este correo" |
| USR-02 | Editar datos y rol | El cambio de rol queda en bitácora con valor anterior y nuevo |
| USR-03 | Desactivar y reactivar | Al desactivar se cierran sus sesiones; sus tickets abiertos vuelven a la cola de su grupo y se notifica al coordinador |
| USR-04 | Autenticación segura | Contraseña mínima de 12 caracteres con validadores de Django; bloqueo de 15 min tras 5 intentos fallidos; MFA TOTP obligatorio para Administrador y Coordinador |
| USR-05 | Restablecer contraseña | Enlace de un solo uso, válido 1 h; la respuesta es igual exista o no el correo |
| USR-06 | Listar y buscar | Filtros por rol, estado y entidad; búsqueda por nombre o correo; 25 por página |

### 4.2 TKT — Gestión de tickets

| ID | Requisito | Criterio de aceptación |
| --- | --- | --- |
| TKT-01 | Crear ticket en un formulario de una pantalla: asunto, descripción, solicitante, tipo, impacto, urgencia, categoría opcional, anexos | Botón "Nuevo ticket" visible en todas las pantallas; la entidad se deriva del solicitante; número legible SD-AAAA-NNNNNN consecutivo por año |
| TKT-02 | Prioridad automática por matriz | Se recalcula al cambiar impacto o urgencia; el Coordinador puede forzarla con justificación obligatoria |
| TKT-03 | Asignar a grupo y agente | Asignación automática al grupo por defecto de la subcategoría; botón "Tomar" para el agente; solo se asignan agentes activos, del grupo y sin ausencia vigente |
| TKT-04 | Hilo de seguimiento | Comentarios públicos (se envían por correo) y notas internas (no se envían, fondo distinto); cada cambio de campo genera un evento en el hilo; tiempo dedicado opcional en minutos |
| TKT-05 | Anexos | Hasta 10 archivos por mensaje y 25 MB cada uno; lista blanca de extensiones (pdf, docx, xlsx, pptx, odt, ods, png, jpg, gif, txt, csv, zip, eml, msg); tipo verificado por contenido; escaneo antivirus; descarga solo con permiso sobre el ticket |
| TKT-06 | Transiciones de estado | Solo las de la sección 2.5; una transición inválida responde con mensaje claro y no guarda cambios |
| TKT-07 | SLA visible | Tiempo restante y color (verde > 25 %, amarillo ≤ 25 %, rojo incumplido) en lista y detalle |
| TKT-08 | Vistas de trabajo | "Mis tickets", "Sin asignar de mis grupos", "Por vencer" e "Incumplidos"; filtros combinables; el agente puede guardar filtros propios |
| TKT-09 | Vincular y fusionar | Relación "duplicado de" o "relacionado con"; fusionar cancela el duplicado y copia sus anexos al principal |
| TKT-10 | Encuesta de satisfacción | Al resolver se envía enlace de calificación 1 a 5 válido 7 días; alimenta el indicador CSAT del dashboard |
| TKT-11 | Edición concurrente | Si dos usuarios editan el mismo ticket, el segundo recibe aviso de cambio y no sobrescribe (bloqueo optimista por versión) |
| TKT-12 | Edición de datos del ticket | Agente (de su grupo o asignado), Coordinador y Administrador editan asunto, descripción, tipo, servicio y categoría, impacto y urgencia, canal y solicitante (la entidad se deriva del solicitante). Cada cambio guarda valor anterior y nuevo en la línea de tiempo y en la bitácora; la descripción anterior se conserva completa. El número no cambia al cambiar el tipo. Los cambios que afectan prioridad o SLA los recalculan con las reglas de 2.3 y 2.4. Tickets Cerrados y Cancelados no se editan; en Resuelto no cambia el tipo (ver 2.1). El Solicitante no edita datos. Bloqueo optimista (TKT-11) |

### 4.3 MAIL — Integración con correo electrónico

| ID | Requisito | Criterio de aceptación |
| --- | --- | --- |
| MAIL-01 | Leer el buzón IMAP configurado | Lectura cada 60 s; credenciales cifradas; estado de la última lectura visible al Administrador |
| MAIL-02 | Correo nuevo crea ticket | Ticket en estado Nuevo, canal Correo, asunto y cuerpo del correo, todos los anexos e imágenes incrustadas como anexos; sin intervención manual |
| MAIL-03 | Respuesta se agrega al ticket existente | Se reconoce por la etiqueta \[SD-AAAA-NNNNNN\] en el asunto o por las cabeceras In-Reply-To y References; se agrega como comentario público con sus anexos |
| MAIL-04 | Identificar solicitante y entidad | Búsqueda por correo; si no existe, se crea un contacto; la entidad se deduce por el dominio; dominio desconocido asigna la entidad "Por identificar" |
| MAIL-05 | Acuse de recibo | Respuesta automática con número de ticket en menos de 2 min desde la lectura |
| MAIL-06 | Sin duplicados | El mismo Message-ID nunca genera dos tickets ni dos comentarios |
| MAIL-07 | Protección contra bucles y spam | Se ignoran respuestas automáticas (Auto-Submitted, X-Autoreply, Precedence bulk), correos del propio buzón y más de 20 correos por hora del mismo remitente; quedan en la bandeja de rechazados |
| MAIL-08 | Anexos no permitidos | No se guardan; se deja nota interna y se informa al remitente |
| MAIL-09 | Trazabilidad | El .eml original se conserva 90 días vinculado al ticket |

### 4.4 PER — Gestión de personal

| ID | Requisito | Criterio de aceptación |
| --- | --- | --- |
| PER-01 | Registrar ficha | Nombre, documento, cargo, nivel (N1 a N3), grupos, especialidades por servicio, contacto, fecha de ingreso, estado y usuario vinculado opcional |
| PER-02 | Registrar ausencias | Rango de fechas y tipo; durante la ausencia no aparece como asignable y la agenda la muestra |
| PER-03 | Consultar directorio | Filtros por grupo, nivel, especialidad y estado; la ficha muestra carga actual (tickets y tareas abiertos) |
| PER-04 | Retirar personal | Un asistente obliga a reasignar sus tickets y tareas abiertos antes de confirmar |
| PER-05 | Datos sensibles | Documento y teléfono personal visibles solo para Administrador y Coordinador |

### 4.5 CON — Registro de contratos

| ID | Requisito | Criterio de aceptación |
| --- | --- | --- |
| CON-01 | Registrar entidades | NIT único con dígito de verificación validado, dominios de correo y contacto principal |
| CON-02 | Registrar contrato | Número, entidad, objeto, modalidad, valor en COP, inicio, fin, supervisor de la entidad, responsable interno, estado, horas de soporte contratadas y SLA propio opcionales, documentos |
| CON-03 | Modificaciones | Otrosíes y prórrogas con fecha y valor nuevos; el historial conserva los valores anteriores |
| CON-04 | Pólizas | Tipo, aseguradora, número, vigencia; alerta a 30 y 15 días del vencimiento |
| CON-05 | Alertas de vencimiento | Contrato a 60, 30 y 15 días del fin; se envían al responsable interno y al Coordinador |
| CON-06 | Hitos y agenda | Hitos del contrato (informes, pagos, entregas) aparecen automáticamente en la agenda |
| CON-07 | Consumo | La ficha muestra tickets atendidos, cumplimiento de SLA y horas registradas frente a horas contratadas |

### 4.6 AGE — Agenda de fechas importantes

| ID | Requisito | Criterio de aceptación |
| --- | --- | --- |
| AGE-01 | Calendario | Vistas mes, semana y lista; carga en menos de 1 s para un mes con 500 eventos |
| AGE-02 | Crear evento | Título, tipo, fecha y hora o día completo, responsable, participantes, vínculo a contrato, tarea o ticket, recordatorio 1 día o 1 h antes |
| AGE-03 | Eventos automáticos | Vencimientos de contratos, pólizas, hitos, ausencias y fechas fin de tareas aparecen con candado y se editan en su origen |
| AGE-04 | Lectura visual | Un color por tipo con leyenda; festivos de Colombia sombreados; filtros por tipo y responsable |
| AGE-05 | Exportar | Descarga .ics del rango visible |

### 4.7 TAR — TO-DO de tareas

| ID | Requisito | Criterio de aceptación |
| --- | --- | --- |
| TAR-01 | Crear tarea | Título, descripción, responsable, prioridad, inicio, fin de línea base, vínculo opcional a contrato o ticket, lista de verificación con pesos |
| TAR-02 | Ver avance | Tablero (Pendiente, En curso, Bloqueada, Completada) y lista; cada tarjeta muestra barra de avance, porcentaje y semáforo |
| TAR-03 | Actualizar avance | Marcar un ítem recalcula el porcentaje al instante sin recargar la página |
| TAR-04 | Reprogramar | Cambiar la fecha fin vigente exige justificación; la línea base no cambia |
| TAR-05 | Bloquear | Estado Bloqueada exige motivo |
| TAR-06 | Cerrar y reabrir | Cerrar fija 100 %, fecha real y lecciones aprendidas opcionales; solo el Coordinador reabre |
| TAR-07 | Subtareas | Un nivel; el avance del padre se calcula según la sección 2.6 |
| TAR-08 | Recordatorio | Correo diario a las 7:00 con tareas vencidas y que vencen hoy |

### 4.8 REP — Reportes y estadísticas

| ID | Requisito | Criterio de aceptación |
| --- | --- | --- |
| REP-01 | Catálogo de reportes | Los ocho reportes de la sección 11.1 disponibles desde una sola pantalla |
| REP-02 | Filtros comunes | Rango de fechas, entidad, contrato, grupo, agente, tipo, prioridad y categoría |
| REP-03 | Exportar | XLSX, PDF con membrete y CSV UTF-8 con BOM; el archivo indica filtros, fecha de generación y usuario |
| REP-04 | Reportes grandes | Más de 10.000 filas se generan en segundo plano y se notifica con enlace válido 7 días |
| REP-05 | Informe mensual por contrato | Programable; se envía el primer día hábil de cada mes al responsable interno |
| REP-06 | Trazabilidad | Cada exportación queda en bitácora con usuario y filtros |

### 4.9 DSH — Dashboard

| ID | Requisito | Criterio de aceptación |
| --- | --- | --- |
| DSH-01 | Vista por rol | Coordinador y Administrador ven la operación completa; el Agente ve sus indicadores; Consulta ve sus entidades |
| DSH-02 | Filtros | Periodo (hoy, 7 días, mes, trimestre, personalizado) y entidad |
| DSH-03 | Navegación desde el indicador | Clic en una cifra abre la lista de tickets o tareas que la componen |
| DSH-04 | Frescura | Datos con máximo 5 min de antigüedad; la hora de cálculo se muestra |

## 5. Requisitos no funcionales

Los valores de esta tabla son metas verificables; los que se miden en producción se vigilan con las alertas de la sección 14.

| ID | Categoría | Requisito | Cómo se verifica |
| --- | --- | --- | --- |
| RNF-01 | Rendimiento | Percentil 95 de respuesta < 800 ms en listas y detalle con 200 usuarios concurrentes y 300.000 tickets | Prueba de carga con Locust antes de cada versión mayor |
| RNF-02 | Rendimiento | Ninguna vista ejecuta más de 20 consultas SQL | Prueba con assertNumQueries en vistas principales |
| RNF-03 | Disponibilidad | 99,5 % mensual en horario hábil | Monitor externo de /health/ cada minuto |
| RNF-04 | Recuperación | RPO 15 min, RTO 4 h | Prueba de restauración trimestral documentada |
| RNF-05 | Seguridad | Controles OWASP ASVS nivel 2: HTTPS con HSTS, CSRF, cookies Secure y HttpOnly, CSP sin scripts en línea, cabeceras de seguridad | django check --deploy sin advertencias; escaneo OWASP ZAP en CI |
| RNF-06 | Seguridad | Dependencias sin vulnerabilidades altas o críticas conocidas | pip-audit y Dependabot en CI |
| RNF-07 | Protección de datos | Cumplimiento Ley 1581 de 2012 y Decreto 1377 de 2013: aviso de privacidad, finalidad, acceso solo por rol, registro de consultas a datos personales | Revisión del oficial de datos antes de salir a producción |
| RNF-08 | Retención | Tickets y bitácora 5 años; .eml 90 días; anexos de tickets cerrados 5 años | Tarea programada de depuración con prueba automatizada |
| RNF-09 | Accesibilidad | WCAG 2.1 nivel AA: contraste 4,5:1, navegación por teclado, etiquetas en formularios | axe-core en pruebas E2E |
| RNF-10 | Compatibilidad | Últimas dos versiones de Chrome, Edge y Firefox; diseño adaptable desde 360 px | Pruebas E2E en Chromium y Firefox |
| RNF-11 | Mantenibilidad | Cobertura de pruebas ≥ 85 % en dominio y servicios, ≥ 75 % global | Reporte de coverage en CI; el pipeline falla por debajo |
| RNF-12 | Observabilidad | Logs estructurados JSON con ID de petición; errores en Sentry | Revisión en ambiente de pruebas |
| RNF-13 | Idioma y formato | Español de Colombia; fechas dd/mm/aaaa; moneda COP con separador de miles punto | Pruebas de plantillas y exportaciones |

## 6. Diseño de interfaz

La interfaz se construye con plantillas de Django renderizadas en servidor, Bootstrap 5.3 y htmx: cada pantalla tiene una acción principal evidente, las tareas frecuentes se completan en tres pasos o menos y ningún estado se comunica solo con color.

### 6.1 Principios

1. **Una acción principal por pantalla**, en botón primario arriba a la derecha; las secundarias en botones discretos o menú "Más".
2. **Jerarquía de tres niveles**: título de página (24 px), encabezados de bloque (18 px), texto (15 px). Máximo dos pesos de fuente.
3. **Estados con texto + ícono + color**: por ejemplo, la prioridad se muestra como etiqueta "P1 Crítica" con su color, nunca solo un punto rojo.
4. **Lenguaje del usuario**: "Tomar ticket", "Esperando al usuario", "Vence en 2 h"; nada de códigos internos en pantalla.
5. **Formularios cortos**: campos opcionales plegados en "Más detalles"; valores por defecto inteligentes; validación en línea al salir de cada campo.
6. **Confirmación solo para lo irreversible** (desactivar, cancelar, retirar); el resto se guarda con mensaje "Guardado" y opción de deshacer durante 10 s donde aplique.

### 6.2 Navegación

Barra lateral izquierda fija, plegable en móvil, con ocho entradas en este orden: Inicio (dashboard), Tickets, Tareas, Agenda, Contratos, Personal, Reportes y Administración. Cada rol ve solo las entradas que puede usar. La barra superior contiene búsqueda global (número de ticket, asunto, solicitante, contrato), el botón "Nuevo ticket", la campana de notificaciones y el menú de usuario. Las rutas son legibles: /tickets/SD-2026-000123/.

### 6.3 Pantallas principales

| Pantalla | Contenido | Acción principal |
| --- | --- | --- |
| Inicio | Tarjetas de indicadores, gráfico de tendencia, lista "Por vencer" | Clic en un indicador |
| Lista de tickets | Pestañas de vistas (Mis tickets, Sin asignar, Por vencer, Incumplidos), filtros en una fila, tabla con número, asunto, solicitante, prioridad, estado, SLA restante, grupo (solo personal interno) y asignado | Nuevo ticket |
| Detalle de ticket | Columna izquierda (70 %): hilo cronológico y caja de respuesta con pestañas "Responder al usuario" y "Nota interna". Columna derecha (30 %): estado, prioridad, SLA, asignación, categoría, entidad, contrato, tickets vinculados | Responder |
| Tablero de tareas | Cuatro columnas; tarjeta con título, responsable, barra de avance con %, semáforo y fecha fin | Nueva tarea |
| Agenda | Calendario mensual con leyenda de colores y filtros | Nuevo evento |
| Ficha de contrato | Datos, vigencia con barra de tiempo consumido, pólizas, modificaciones, hitos, consumo de horas y SLA | Editar |
| Directorio de personal | Tarjetas o tabla con estado, nivel, grupos y carga actual | Nuevo integrante |
| Reportes | Catálogo en tarjetas; al elegir uno, filtros y botones XLSX, PDF, CSV | Generar |

### 6.4 Flujos de pocos pasos

| Tarea frecuente | Pasos | Clics máximos |
| --- | --- | --- |
| Crear ticket | Nuevo ticket → completar asunto, solicitante, descripción → Crear | 3 |
| Tomar un ticket sin asignar | Vista "Sin asignar" → botón "Tomar" en la fila | 2 |
| Responder y resolver | Abrir ticket → escribir respuesta → "Enviar y resolver" (pide código de cierre en el mismo panel) | 3 |
| Escalar | Abrir ticket → "Escalar" → elegir grupo y motivo → Confirmar | 4 |
| Avanzar una tarea | Abrir tarjeta → marcar ítem del checklist (el % se actualiza solo) | 2 |
| Ver qué vence esta semana | Agenda → vista Semana | 2 |
| Exportar cumplimiento de SLA del mes | Reportes → "Cumplimiento de SLA" → periodo "Mes anterior" → XLSX | 4 |

### 6.5 Sistema visual

| Elemento | Regla |
| --- | --- |
| Prioridad | P1 rojo, P2 naranja, P3 azul, P4 gris; siempre con texto |
| SLA | Verde con más de 25 % restante, ámbar 25 % o menos, rojo incumplido, gris pausado; con tiempo en texto |
| Semáforo de tareas | Verde, amarillo, rojo según sección 2.6, con la palabra "A tiempo", "En riesgo" o "Atrasada" |
| Densidad | Tablas con filas de 44 px; modo compacto opcional de 36 px para agentes |
| Vacíos | Cada lista vacía explica por qué y ofrece la acción para llenarla |
| Carga | Indicador en el botón que dispara la acción; esqueleto de tabla en listas que tardan más de 300 ms |
| Errores de formulario | Mensaje bajo el campo en rojo con ícono, y resumen arriba con enlaces a cada campo |

La paleta y la tipografía se definen como variables CSS en un solo archivo (static/css/tokens.css) para que la entidad o la empresa ajuste su identidad sin tocar plantillas.

## 7. Arquitectura técnica

Un monolito modular en Django 5.2 LTS con PostgreSQL, y Celery con Redis para todo lo que no debe ocurrir dentro de una petición web (correo, SLA, reportes grandes, recordatorios). No se expone API pública: las únicas respuestas JSON son internas, para el calendario y los gráficos.

&#91;embedded content: arquitectura de despliegue · 9 componentes\]

Nginx entrega un anexo solo después de que Django valida el permiso; el buzón y el antivirus solo los usan los workers, así una falla externa nunca bloquea la pantalla del agente.

### 7.1 Stack

| Capa | Tecnología | Uso |
| --- | --- | --- |
| Lenguaje y framework | Python 3.12, Django 5.2 LTS | Aplicación web, ORM, autenticación, administración |
| Base de datos | PostgreSQL 16 | Datos transaccionales; búsqueda de texto con índices GIN y unaccent |
| Cola y caché | Redis 7 | Broker de Celery, caché del dashboard, sesiones |
| Trabajo asíncrono | Celery 5 + django-celery-beat | Ingesta de correo, SLA, notificaciones, reportes, depuración |
| Servidor | Gunicorn detrás de Nginx | Nginx sirve estáticos y entrega anexos con X-Accel-Redirect tras validar permisos en Django |
| Interfaz | Plantillas Django, Bootstrap 5.3, htmx 2, Alpine.js 3, FullCalendar 6, Chart.js 4 | Sin build de JavaScript complejo; librerías servidas localmente, no desde CDN |
| Archivos | Sistema de archivos en volumen dedicado o almacenamiento S3 compatible (django-storages) | Anexos, .eml, reportes generados |
| Correo entrante | imap-tools (IMAP sobre TLS) | Lectura de buzones |
| Correo saliente | SMTP con TLS mediante el backend de correo de Django | Acuses y notificaciones |
| Seguridad | django-otp (MFA), django-axes (bloqueo), django-csp, nh3 (sanitizar HTML), python-magic, ClamAV (clamd) | Ver RNF-05 |
| Auditoría | django-simple-history + modelo propio AuditEvent | Historial de cambios y registro de accesos y exportaciones |
| Exportación | openpyxl, WeasyPrint, csv estándar | XLSX, PDF, CSV |
| Calendario hábil | Paquete holidays (CO) + tabla de festivos editable | Cálculo de SLA |
| Configuración | django-environ | Variables de entorno, sin secretos en el código |
| Observabilidad | python-json-logger, sentry-sdk | Logs estructurados y errores |

### 7.2 Estructura del proyecto

```
servicedesk/
├── config/
│   ├── settings/ (base.py, dev.py, test.py, prod.py)
│   ├── urls.py, wsgi.py, celery.py
├── apps/
│   ├── core/         # modelos base, permisos, auditoría, calendario hábil, errores
│   ├── accounts/     # USR
│   ├── catalog/      # configuración ITIL: servicios, categorías, matriz, SLA, festivos
│   ├── tickets/      # TKT
│   ├── mailintake/   # MAIL
│   ├── staff/        # PER
│   ├── contracts/    # CON y entidades
│   ├── agenda/       # AGE
│   ├── tasks/        # TAR
│   ├── reports/      # REP
│   └── dashboard/    # DSH
├── templates/   (base.html, componentes en templates/components/)
├── static/      (css/tokens.css, js/, vendor/)
├── tests/e2e/   (Playwright)
├── docs/        (ADR, manual de operación, manual de usuario)
├── docker/      (Dockerfile, nginx.conf, compose.prod.yml)
├── pyproject.toml, requirements/*.txt (con hashes)
└── manage.py
```

Cada app sigue la misma estructura interna: models.py, services.py (operaciones de negocio que escriben), selectors.py (consultas de lectura), forms.py, views.py, urls.py, tasks.py, admin.py y tests/.

### 7.3 Reglas de arquitectura

1. **Vistas delgadas**: una vista valida el formulario, llama un servicio y renderiza. Ninguna regla de negocio vive en vistas, plantillas ni señales.
2. **Servicios transaccionales**: cada servicio que escribe se ejecuta en transaction.atomic y encola tareas Celery con transaction.on\_commit, para no enviar correos de cambios que se revirtieron.
3. **Máquina de estados en un solo lugar**: tickets/workflow.py define las transiciones permitidas, sus validaciones y efectos; vistas, correo y tareas la usan.
4. **Dependencias entre apps en una dirección**: core ← catalog ← accounts, staff, contracts ← tickets, tasks, agenda ← mailintake, reports, dashboard. Una app nunca importa de otra situada a su derecha.
5. **Permisos centralizados**: core/permissions.py expone funciones como can\_view\_ticket(user, ticket) usadas por vistas, selectores y descargas de anexos.
6. **Tiempo**: USE\_TZ=True; todo se guarda en UTC y se muestra en America/Bogota.
7. **Decisiones documentadas**: cada decisión técnica relevante se registra como ADR en docs/adr/.

## 8. Modelo de datos

Treinta y seis modelos repartidos en las once apps. Todos heredan de un modelo base con created\_at, updated\_at, created\_by y updated\_by; las claves primarias son BigAutoField y nada se borra físicamente salvo lo indicado en la política de retención (RNF-08).

### 8.1 Convenciones

- Usuario personalizado desde la primera migración (AUTH\_USER\_MODEL = "accounts.User"), con el correo como identificador.
- Estados y tipos como TextChoices; montos en DecimalField(18, 2); fechas con zona horaria.
- Datos sensibles (documento de identidad, credenciales de buzón) cifrados en reposo con Fernet; la clave vive en variable de entorno.
- Restricciones de negocio también en la base de datos (UniqueConstraint, CheckConstraint), no solo en formularios.
- Los modelos con historial usan django-simple-history: User, Ticket, Entity, Contract, StaffMember, Task y la configuración ITIL.

### 8.2 Entidades por app

| App | Modelo | Campos clave | Restricciones e índices |
| --- | --- | --- | --- |
| accounts | User | email, full\_name, role, entity (FK, opcional), consult\_entities (M2M a Entity), phone, is\_active | email único en minúsculas; role vacío solo para superusuarios; CHECK: Solicitante exige entity y ningún otro rol tiene entity; Consulta usa consult\_entities (al menos una entidad activa, validado en el servicio porque una M2M no admite CHECK) |
| accounts | Contact | email, name, entity (FK), user (FK, opcional) | email único; todo solicitante de un ticket es un Contact |
| catalog | Service | name, description, is\_active | name único |
| catalog | Category | service, parent (FK a sí misma), name, level 1-2, default\_ticket\_type, default\_priority | único (service, parent, name); una subcategoría no tiene hijos; el grupo por defecto de cada subcategoría vive en staff.CategoryRouting (regla de dependencias, 7.3) |
| catalog | PriorityMatrix | impact, urgency, priority | único (impact, urgency); 9 filas |
| catalog | BusinessCalendar | name, is\_24x7, work\_hours (JSON por día) | — |
| catalog | Holiday | calendar, date, name | único (calendar, date) |
| catalog | SLAPolicy | name, is\_default | name único; solo una política por defecto; el contrato apunta a su política con Contract.sla\_policy (regla de dependencias, 7.3) |
| catalog | SLATarget | policy, priority, response\_minutes, resolution\_minutes, calendar | único (policy, priority) |
| catalog | ClosureCode | code, name, applies\_to | code único |
| staff | SupportGroup | name, level (N1-N3), coordinator (FK User) | name único |
| staff | StaffMember | user (1:1, opcional), document\_number (cifrado), position, level, groups (M2M), skills (M2M Service), hire\_date, status | — |
| staff | Absence | staff, start\_date, end\_date, kind | CHECK end\_date ≥ start\_date |
| contracts | Entity | nit, dv, name, is\_placeholder, main\_contact\_name, main\_contact\_email, main\_contact\_phone (texto, sin FK a accounts), is\_active | nit solo dígitos, entre 6 y 10; nit único cuando no es placeholder; nit obligatorio salvo placeholder; como máximo una entidad placeholder ("Por identificar", MAIL-04); el dígito de verificación (algoritmo DIAN) se valida en el modelo y el servicio |
| contracts | EntityDomain | entity, domain | domain en minúsculas y único en toda la tabla; se rechazan formatos inválidos y dominios de correo público (lista configurable PUBLIC\_EMAIL\_DOMAINS) |
| contracts | Contract | number, entity, object, modality, value, start\_date, end\_date, entity\_supervisor, internal\_owner, status, contracted\_hours, sla\_policy | único (entity, number); índice (status, end\_date) |
| contracts | ContractAmendment | contract, kind (otrosí, prórroga, adición, suspensión), date, new\_end\_date, value\_delta, description | — |
| contracts | InsurancePolicy | contract, kind, insurer, number, start\_date, end\_date | índice end\_date |
| contracts | ContractMilestone | contract, name, due\_date, completed\_at | índice due\_date |
| contracts | ContractDocument | contract, file, name, kind | — |
| tickets | Ticket | number, ticket\_type, subject, description, requester (Contact), entity, contract, channel, status, impact, urgency, priority, priority\_overridden, category, group, assignee, response\_due, resolution\_due, first\_response\_at, resolved\_at, closed\_at, sla\_paused\_at, paused\_seconds, response\_breached, resolution\_breached, closure\_code, resolution\_note, csat\_score, version, search\_vector | number único; índices (status, group), (assignee, status), (entity, created\_at); índice parcial en resolution\_due para estados abiertos; GIN en search\_vector |
| tickets | TicketComment | ticket, author\_user u author\_contact, kind (público, interno, sistema), body (HTML saneado), time\_spent\_minutes, inbound\_email | CHECK exactamente un autor salvo kind sistema; índice (ticket, created\_at) |
| tickets | Attachment | ticket, comment (vacío en los anexos de la descripción, como los del correo que crea el ticket), file, original\_name, size, content\_type, sha256, scan\_status, is\_inline (imagen incrustada), uploaded\_by (vacío si llegó por correo) | índice (ticket); los infectados no se guardan; CHECK: un anexo de un comentario exige uploaded\_by |
| tickets | TicketStatusChange | ticket, from\_status, to\_status, changed\_by, changed\_at | índice (ticket, changed\_at); base de métricas de tiempo |
| tickets | TicketLink | from\_ticket, to\_ticket, kind | único (from, to, kind) |
| tickets | SavedFilter | user, name, query (JSON) | único (user, name) |
| mailintake | Mailbox | address, host, port, credentials (cifrado), folder, default\_ticket\_type, is\_active, last\_polled\_at, last\_error | address único |
| mailintake | InboundEmail | mailbox, message\_id, in\_reply\_to, references, from\_address, subject, received\_at, status (pendiente, procesado, rechazado, error), reason, ticket, eml\_file, is\_reply (respuesta en espera de MAIL-03), attempts, next\_attempt\_at | message\_id único (garantiza MAIL-06); CHECK procesado exige ticket y pendiente no lo tiene; ticket no cambia una vez asignado (trigger) |
| mailintake | OutboundEmail | ticket, message\_id, to, subject, status, sent\_at, error | message\_id único; permite enlazar respuestas |
| agenda | Event | title, kind, start, end, all\_day, owner, participants (M2M), source (GenericForeignKey), is\_locked, remind\_before | índice (start, end) |
| tasks | Task | title, description, owner, priority, status, parent, contract, ticket, start\_date, baseline\_end, current\_end, actual\_end, progress\_manual, progress (calculado), blocked\_reason, lessons\_learned | CHECK progress entre 0 y 100; CHECK progress\_manual en (0, 25, 50, 75, 100) |
| tasks | ChecklistItem | task, text, weight, is\_done, done\_at, order | CHECK weight > 0 |
| tasks | TaskDateChange | task, old\_end, new\_end, reason, changed\_by | reason obligatorio |
| reports | ReportRun | report\_code, params (JSON), file\_format, status, file, row\_count, requested\_by, expires\_at | índice (requested\_by, created\_at) |
| core | AuditEvent | actor, action, object\_type, object\_id, ip, user\_agent, detail (JSON), at | solo inserción; índice (object\_type, object\_id), (actor, at) |
| core | Notification | user, kind, text, url, read\_at | índice (user, read\_at) |

### 8.3 Reglas derivadas que mantienen los servicios

- Ticket.contract = contrato en ejecución de la entidad en la fecha de creación; si hay varios, el de fecha de inicio más reciente; si no hay, queda vacío y el ticket usa la política SLA por defecto.
- Task.progress se recalcula en el servicio que cambia el checklist, el avance manual o las subtareas; nunca en la vista.
- Ticket.search\_vector se actualiza con un trigger de PostgreSQL definido en una migración, para que la búsqueda funcione también con cargas masivas.

## 9. Integración con correo electrónico

Cada correo se procesa una sola vez gracias al Message-ID único, y cada paso es reintentable sin efectos duplicados. La lectura y el procesamiento son tareas Celery separadas: la primera solo descarga y registra; la segunda decide y crea.

### 9.1 Conexión al buzón

El buzón de soporte es **IMAP**, confirmado como única opción. La conexión usa TLS en el puerto 993 (IMAPS) con la librería imap-tools. La autenticación es OAuth2 si el servidor lo soporta; si no, una contraseña de aplicación dedicada a este buzón, nunca la de una persona. Se leen todos los mensajes que estén en la carpeta configurada (por defecto INBOX), leídos o no, sin marcarlos como leídos al descargarlos (BODY.PEEK); una vez registrados, se mueven a la carpeta Procesados. Así, un correo que alguien abrió en un cliente de correo antes de la lectura no se queda sin procesar, y nada se procesa dos veces. El correo saliente usa SMTP con la misma cuenta, con STARTTLS en el puerto 587 o TLS en el 465.

Credenciales cifradas en Mailbox.credentials. Si una lectura falla tres veces seguidas, se registra en last\_error, se notifica al Administrador y el estado aparece en rojo en Administración → Buzones.

### 9.2 Flujo de procesamiento

1. **poll\_mailbox** (cada 60 s por buzón, con bloqueo en Redis para que no corran dos a la vez): descarga los mensajes nuevos, guarda el .eml en almacenamiento y crea InboundEmail en estado pendiente. Si el Message-ID ya existe, lo omite. Mueve el mensaje a la carpeta "Procesados" del buzón.
2. **process\_inbound\_email** (una tarea por correo): analiza el .eml con el módulo email de Python (policy.default).
3. **Filtros de rechazo** — el correo pasa a estado rechazado con motivo si:
   1. trae Auto-Submitted distinto de "no", X-Autoreply, X-Autorespond o Precedence bulk, junk o list;
   2. el remitente es uno de los buzones del sistema;
   3. el remitente superó 20 correos en la última hora;
   4. Authentication-Results reporta dmarc=fail.
4. **Hilo**: busca el ticket por la etiqueta \[SD-AAAA-NNNNNN\] del asunto; si no la hay, por In-Reply-To y References contra OutboundEmail.message\_id e InboundEmail.message\_id.
   1. Ticket encontrado y abierto o resuelto → comentario público; si estaba Resuelto, se reabre (regla 2.5).
   2. Ticket encontrado y cerrado o cancelado → ticket nuevo vinculado como "relacionado con".
   3. Sin ticket → ticket nuevo, con el tipo por defecto del buzón (default\_ticket\_type), impacto Medio y urgencia Media, que se ajustan en el triaje.
5. **Solicitante**: Contact por correo del remitente, o se crea; entidad por dominio del correo (EntityDomain) o "Por identificar". Si responde a un ticket alguien distinto del solicitante y de otra entidad, el comentario entra como nota interna marcada "remitente no reconocido".
6. **Contenido**: se usa la parte text/plain; si solo hay HTML, se sanea con nh3 (sin scripts, estilos ni imágenes remotas) y se convierte a texto plano; el HTML nunca se guarda ni se muestra. El cuerpo admite 20.000 caracteres; lo que sobra se recorta con un aviso. En respuestas se recorta el texto citado (separadores "El … escribió:", "On … wrote:", bloque "De: / Enviado:" de Outlook); el original completo queda en el .eml.
7. **Anexos**: cada parte con nombre de archivo o Content-ID se valida por extensión, tamaño, tipo real (python-magic) y ClamAV. Las válidas se guardan como Attachment con hash SHA-256; las inválidas generan una sola nota interna y se informan en el acuse; nunca impiden crear el ticket. Todas las imágenes incrustadas se guardan, marcadas como tales, sin importar su tamaño. Valen los límites por mensaje de TKT-05: solo ocupan cupo los archivos aceptados y los anexos normales van antes que las imágenes incrustadas. Un archivo sin nombre recibe uno según su tipo real.
8. **Cierre**: InboundEmail queda procesado con el ticket enlazado; se encola el acuse de recibo con transaction.on\_commit.

Si el paso 2 o posteriores fallan por un error inesperado, la tarea reintenta 5 veces con espera exponencial (30 s a 8 min); después el correo queda en estado error, visible en la bandeja de rechazados con botón "Reprocesar".

### 9.3 Correo saliente

- Asunto con la etiqueta: "\[SD-2026-000123\] Asunto original".
- Message-ID propio guardado en OutboundEmail; In-Reply-To y References apuntan al último mensaje del hilo, para que el cliente de correo agrupe la conversación.
- Acuses y notificaciones automáticas llevan Auto-Submitted: auto-replied, para evitar bucles con otros sistemas.
- Plantillas de correo editables por el Administrador en HTML y texto plano, con variables limitadas ({{ticket.number}}, {{ticket.subject}}, {{solicitante.nombre}}, {{enlace}}).
- Los comentarios públicos se envían al solicitante y a los contactos en copia del correo original; las notas internas nunca se envían.

### 9.4 Bandeja de rechazados

Pantalla para Administrador y Coordinador con remitente, asunto, fecha, motivo y acciones "Crear ticket de todos modos", "Reprocesar" y "Descartar". Toda acción queda en la bitácora.

## 10. Tareas asíncronas, notificaciones y cálculo de SLA

Doce tareas programadas y tres colas de Celery sostienen el correo, el SLA, los recordatorios y los reportes; todas son idempotentes y pueden ejecutarse dos veces sin duplicar efectos.

### 10.1 Colas y configuración de Celery

- Colas: **mail** (lectura y envío), **default** (SLA, notificaciones, recordatorios), **reports** (exportaciones grandes), cada una con sus propios workers para que un reporte pesado no retrase el correo.
- task\_acks\_late=True y task\_reject\_on\_worker\_lost=True; límite de tiempo de 10 min por tarea (30 min en reports).
- Toda tarea recibe IDs, no objetos, y relee el estado desde la base de datos al iniciar.
- Las tareas periódicas usan bloqueo en Redis con expiración para evitar ejecuciones solapadas.

### 10.2 Tareas programadas

| Tarea | Frecuencia | Qué hace |
| --- | --- | --- |
| poll\_mailbox | Cada 60 s por buzón | Sección 9.2, paso 1 |
| process\_pending\_inbound | Cada 60 s | Vuelve a encolar los correos pendientes cuyo reintento venció o cuya tarea se perdió (9.2) |
| check\_sla | Cada 60 s | Marca incumplimientos y envía alertas al 75 % y 100 % |
| auto\_close\_resolved | Cada hora | Cierra tickets Resueltos con 3 días hábiles sin respuesta |
| agenda\_reminders | Cada 5 min | Envía recordatorios de eventos próximos |
| refresh\_dashboard | Cada 5 min | Recalcula y guarda en caché los indicadores (DSH-04) |
| recompute\_task\_health | Cada día, 0:30 | Recalcula avance planificado, SPI y semáforo de tareas abiertas |
| contract\_alerts | Cada día, 6:00 | Alertas de vencimiento de contratos y pólizas (CON-04, CON-05) |
| task\_reminders | Días hábiles, 7:00 | Correo de tareas vencidas y del día (TAR-08) |
| monthly\_contract\_reports | Primer día hábil del mes, 6:00 | Genera y envía el informe por contrato (REP-05) |
| purge\_retention | Cada día, 2:00 | Depura .eml, reportes vencidos y datos fuera de retención (RNF-08) |
| load\_holidays | 1 de diciembre | Carga los festivos de Colombia del año siguiente para revisión |

### 10.3 Cálculo de SLA

El servicio core/business\_time.py expone dos funciones puras, probadas de forma exhaustiva:

- **add\_business\_minutes(inicio, minutos, calendario)** → fecha y hora en que se cumplen esos minutos hábiles.
- **business\_minutes\_between(inicio, fin, calendario)** → minutos hábiles transcurridos.

Reglas:

1. Al crear el ticket: response\_due = add\_business\_minutes(creado, meta\_respuesta) y resolution\_due = add\_business\_minutes(creado, meta\_resolución), con la política del contrato o la de por defecto.
2. **Primera respuesta** = primer comentario público de un agente; los acuses automáticos no cuentan.
3. **Pausa**: al entrar en En espera se guarda sla\_paused\_at; al salir se suman los minutos hábiles pausados a paused\_seconds y resolution\_due se recalcula sumando ese tiempo. La meta de primera respuesta no se pausa.
4. **Cambio de prioridad**: la nueva fecha = add\_business\_minutes(creado, nueva\_meta + tiempo pausado). Si ya está vencida, se marca incumplido de inmediato.
5. **Reapertura**: el reloj de resolución continúa; el tiempo entre Resuelto y la reapertura cuenta como pausa.
6. Un ticket incumplido sigue incumplido aunque se recalcule después; el indicador se congela al momento del incumplimiento.

Cumplimiento de SLA de resolución en un periodo = tickets resueltos en el periodo sin incumplir ÷ tickets resueltos en el periodo × 100.

### 10.4 Notificaciones

Cada notificación se guarda en Notification (campana en la interfaz) y, si el usuario no la desactivó en su perfil, se envía por correo.

| Evento | Destinatarios |
| --- | --- |
| Ticket asignado a mí o a mi grupo sin agente | Agente asignado o miembros del grupo |
| Comentario del solicitante en mi ticket | Agente asignado |
| SLA al 75 % | Agente asignado |
| SLA incumplido | Agente asignado y coordinador del grupo |
| Ticket P1 creado | Coordinador y grupo asignado, de inmediato |
| Tarea asignada, reprogramada o bloqueada | Responsable y Coordinador |
| Vencimiento de contrato o póliza | Responsable interno y Coordinador |
| Fallo de lectura de buzón | Administradores |
| Reporte en segundo plano listo | Quien lo pidió |

## 11. Reportes y dashboard

Ocho reportes exportables y doce indicadores cubren la operación; reportes y dashboard comparten las mismas funciones de cálculo en apps/reports/metrics.py, de modo que una cifra nunca difiere entre pantalla y archivo.

### 11.1 Catálogo de reportes

| Código | Reporte | Contenido | Agrupación |
| --- | --- | --- | --- |
| R1 | Tickets del periodo | Listado con todos los campos y tiempos | Ninguna (detalle) |
| R2 | Cumplimiento de SLA | Respuesta y resolución, cumplidos e incumplidos | Prioridad, entidad, contrato |
| R3 | Productividad por agente | Resueltos, tiempo medio de resolución, horas registradas, CSAT | Agente, grupo |
| R4 | Categorías más frecuentes | Volumen y tiempo medio por categoría | Servicio, categoría |
| R5 | Backlog y antigüedad | Abiertos por rango de antigüedad (0-2, 3-5, 6-10, más de 10 días hábiles) | Grupo, prioridad |
| R6 | Informe de contrato | Tickets, SLA, horas consumidas frente a contratadas, hitos, pólizas | Contrato (uno por informe) |
| R7 | Avance de tareas | Avance real, planificado, SPI, semáforo, reprogramaciones | Responsable, contrato |
| R8 | Satisfacción | Encuestas enviadas, respondidas, promedio y distribución 1-5 | Entidad, agente |

### 11.2 Indicadores del dashboard

Las metas son valores iniciales sugeridos y se ajustan en la configuración.

| Indicador | Fórmula | Meta inicial |
| --- | --- | --- |
| Backlog abierto | Tickets en Nuevo, Asignado, En progreso o En espera | Tendencia decreciente |
| Creados vs. resueltos | Conteo diario en el periodo | Resueltos ≥ creados |
| Cumplimiento SLA respuesta | Con primera respuesta a tiempo ÷ con primera respuesta × 100 | ≥ 95 % |
| Cumplimiento SLA resolución | Sección 10.3 | ≥ 90 % |
| Tiempo medio de resolución (MTTR) | Promedio de minutos hábiles entre creación y resolución, sin pausas, por prioridad | Por debajo de la meta SLA de cada prioridad |
| Resolución en primer nivel | Resueltos por grupo N1 sin escalar ÷ resueltos × 100 | ≥ 60 % |
| Tasa de reapertura | Reabiertos ÷ resueltos × 100 | ≤ 5 % |
| Satisfacción (CSAT) | Promedio de calificaciones 1-5 | ≥ 4,2 |
| Tickets por vencer | Abiertos con 25 % o menos de tiempo restante | 0 sin atender |
| Carga por agente | Abiertos asignados por agente activo | Dispersión baja entre agentes |
| Tareas en riesgo o atrasadas | Tareas abiertas en amarillo o rojo | 0 en rojo |
| Contratos por vencer | Contratos en ejecución con fin en 60 días o menos | Todos con plan de renovación o cierre |

### 11.3 Disposición del dashboard

1. **Fila 1 — seis tarjetas**: Backlog, Por vencer, Cumplimiento SLA resolución, MTTR, CSAT, Tareas atrasadas. Cada tarjeta muestra el valor, la variación frente al periodo anterior y un color frente a la meta.
2. **Fila 2 — dos gráficos**: líneas de creados vs. resueltos (últimos 30 días) y barras de cumplimiento de SLA por prioridad.
3. **Fila 3 — tres listas cortas** (cinco elementos y enlace "Ver todos"): tickets por vencer, tareas atrasadas, contratos y pólizas por vencer.

El Agente ve la misma estructura limitada a sus tickets y tareas. Los gráficos usan Chart.js con datos JSON servidos por vistas internas; cada gráfico tiene una tabla equivalente accesible para lectores de pantalla.

### 11.4 Generación de archivos

- XLSX con encabezado de filtros, fecha y usuario; columnas con formato de fecha y número; primera fila fija y filtros de Excel activos.
- PDF con WeasyPrint desde plantilla HTML con membrete, numeración de páginas y tabla resumen antes del detalle.
- CSV UTF-8 con BOM y separador punto y coma, para que abra bien en Excel en configuración regional de Colombia.
- Hasta 10.000 filas se generan en la petición; por encima, en la cola reports (REP-04). Las consultas usan iterator() para no cargar todo en memoria.

## 12. Manejo de errores, logging y auditoría

Los errores de negocio se muestran al usuario en lenguaje claro y sin perder lo que escribió; los errores técnicos se registran con un ID de petición que el usuario puede reportar, y ningún detalle interno llega a la pantalla.

### 12.1 Jerarquía de excepciones

Definidas en apps/core/exceptions.py; los servicios solo lanzan estas o ValidationError de Django.

| Excepción | Cuándo | Respuesta al usuario |
| --- | --- | --- |
| DomainError (base) | Regla de negocio incumplida | Mensaje en el formulario, HTTP 422 en peticiones htmx |
| InvalidTransition | Cambio de estado no permitido | "No se puede pasar de Cerrado a En progreso. Cree un ticket nuevo." |
| ConcurrencyConflict | Versión del ticket desactualizada (TKT-11) | "Otra persona modificó este ticket. Revise los cambios y vuelva a guardar." con los cambios resaltados |
| BusinessRuleViolation | Por ejemplo, retirar personal con tickets abiertos | Mensaje con enlace a la acción que lo resuelve |
| ExternalServiceError | Correo, antivirus o almacenamiento no disponibles | Mensaje de reintento; la operación queda pendiente si es posible |

### 12.2 Comportamiento ante fallas de servicios externos

| Falla | Comportamiento |
| --- | --- |
| Antivirus no responde | El anexo se guarda en cuarentena con estado "pendiente de análisis" y no se puede descargar hasta analizarlo (falla cerrada); una tarea reintenta cada 5 min |
| Envío de correo falla | OutboundEmail queda "no enviado"; 5 reintentos con espera exponencial; el hilo del ticket muestra "No enviado" y botón "Reintentar" |
| Buzón inaccesible | Se registra last\_error y se alerta según 9.1; los correos no se pierden porque siguen en el buzón |
| Redis caído | La aplicación web sigue funcionando sin caché; las tareas se encolan al recuperar el broker; /health/ informa estado degradado |
| Base de datos caída | Página 503 de mantenimiento servida por Nginx |

### 12.3 Páginas de error

Plantillas propias para 400, 403, 404 y 500 con el diseño de la aplicación, una explicación breve, un enlace a Inicio y el ID de petición. DEBUG=False en producción; la página 500 no muestra trazas.

### 12.4 Logging

- Formato JSON a stdout (recogido por el orquestador o journald), con timestamp, nivel, logger, request\_id, user\_id, ruta, duración y mensaje.
- Un middleware asigna request\_id (o usa X-Request-ID de Nginx) y lo propaga a las tareas Celery que la petición encola.
- Un filtro enmascara correos, documentos y tokens en los mensajes de log ("j\*\*\*@entidad.gov.co").
- Niveles: INFO en producción; WARNING para reintentos; ERROR para fallas que requieren atención, que además van a Sentry con send\_default\_pii=False.
- Nunca se registran contraseñas, contenido de anexos, cuerpos completos de correo ni credenciales.

### 12.5 Bitácora de auditoría

AuditEvent es solo de inserción (sin edición ni borrado desde la aplicación) y se conserva 5 años. Eventos registrados:

- Inicio de sesión exitoso y fallido, cierre de sesión, bloqueo por intentos, activación de MFA.
- Creación, cambio de rol, desactivación y reactivación de usuarios.
- Cambios en configuración ITIL, buzones y plantillas de correo.
- Exportaciones de reportes, con filtros (REP-06).
- Descargas de anexos y consultas a datos sensibles de personal.
- Acciones en la bandeja de rechazados.

Los cambios de campos de los modelos de negocio quedan en el historial de django-simple-history, visible en cada ficha como pestaña "Historial".

## 13. Pruebas automatizadas e integración continua

Ningún cambio llega a la rama principal sin pasar el pipeline completo: estilo, tipos, seguridad, pruebas con cobertura mínima y migraciones verificadas. Las pruebas usan PostgreSQL real (no SQLite) para que índices, restricciones y triggers se prueben como en producción.

### 13.1 Niveles de prueba

| Nivel | Herramientas | Qué cubre | Volumen orientativo |
| --- | --- | --- | --- |
| Unitarias de dominio | pytest, time-machine | business\_time, matriz de prioridad, máquina de estados, cálculo de avance y SPI, validación de NIT, parser de correo | La mayoría; corren en segundos |
| Servicios e integración | pytest-django, factory\_boy | Servicios con base de datos, restricciones, tareas Celery en modo eager, notificaciones con el backend de correo en memoria | Un archivo por servicio |
| Vistas y permisos | Django test client, pytest parametrizado | Cada fila de la matriz de la sección 3 × cada rol; códigos HTTP, redirecciones, assertNumQueries (RNF-02) | Matriz completa generada |
| Correo | Corpus de .eml en tests/fixtures/mail | Outlook, Gmail, respuestas citadas, anexos con nombres en UTF-8, imágenes incrustadas, auto-respuestas, Message-ID repetido, anexos prohibidos | Mínimo 30 archivos .eml |
| Extremo a extremo | Playwright (Chromium y Firefox), axe-core | Los siete flujos de la sección 6.4 y accesibilidad de pantallas principales | Uno por flujo |
| Carga | Locust | RNF-01 sobre datos sintéticos de 300.000 tickets | Antes de cada versión mayor |
| Seguridad | bandit, pip-audit, OWASP ZAP baseline | Código, dependencias y aplicación desplegada en pruebas | En cada pipeline (ZAP: nocturno) |

### 13.2 Casos obligatorios

- [ ] SLA: ticket creado viernes 16:30 con P3 vence el miércoles siguiente a las 10:30 (semana sin festivos); ticket creado en festivo; pausa que cruza un fin de semana; cambio de prioridad después de vencer; P1 en calendario 24×7.
- [ ] Máquina de estados: todas las transiciones permitidas pasan y todas las no permitidas lanzan InvalidTransition (prueba generada a partir de la tabla de transiciones).
- [ ] Cierre automático a los 3 días hábiles y reapertura por respuesta del solicitante.
- [ ] Correo: el mismo .eml procesado dos veces crea un solo ticket; una respuesta con etiqueta en el asunto y otra solo con In-Reply-To llegan al mismo ticket; una auto-respuesta no crea ticket.
- [ ] Anexos: archivo .exe renombrado a .pdf es rechazado por tipo real; archivo de prueba EICAR es rechazado; antivirus caído deja el anexo en cuarentena.
- [ ] Permisos: un Agente no ve tickets de grupos ajenos ni descarga sus anexos por URL directa; un Solicitante no ve tickets de otra entidad.
- [ ] Avance de tareas: checklist con pesos 1, 2 y 3 con el de peso 3 hecho da 50 %; tarea padre con subtareas de distinta duración; semáforo rojo por fecha vencida.
- [ ] Concurrencia: dos ediciones con la misma versión, la segunda falla con ConcurrencyConflict.
- [ ] Exportaciones: XLSX y CSV abren con acentos y montos correctos; las cifras coinciden con el dashboard para los mismos filtros.
- [ ] Seguridad de configuración: manage.py check --deploy sin advertencias con settings de producción.

### 13.3 Pipeline de CI (GitHub Actions o GitLab CI)

1. Instalar dependencias desde requirements con hashes.
2. ruff (estilo y errores) y ruff format --check.
3. mypy con django-stubs sobre apps/.
4. bandit y pip-audit; falla con hallazgos altos o críticos.
5. makemigrations --check --dry-run (no hay migraciones pendientes) y migrate sobre base vacía.
6. pytest con cobertura; falla por debajo de los umbrales de RNF-11.
7. Construir imagen Docker y ejecutar Playwright contra ella con docker compose.
8. Publicar imagen etiquetada con el hash del commit solo si todo pasó.

Revisión de código obligatoria por al menos una persona; las ramas siguen el formato tipo/ID-descripción (por ejemplo feat/TKT-03-asignacion-automatica).

## 14. Despliegue, configuración y operación

La aplicación se entrega como una sola imagen Docker que corre en tres roles (web, worker y beat), sobre tres ambientes: desarrollo, pruebas y producción. Producción debe tener copias de seguridad continuas de PostgreSQL y una restauración probada antes de la salida en vivo.

### 14.1 Topología de producción

| Componente | Instancias | Notas |
| --- | --- | --- |
| Nginx | 1 o 2 detrás de balanceador | TLS 1.2+, HSTS, límite de 30 MB por petición, X-Accel-Redirect para anexos |
| web (Gunicorn) | 2 contenedores, 4 workers cada uno | Sin estado; escalan horizontalmente |
| worker-mail | 1 | Cola mail, concurrencia 2 |
| worker-default | 1 | Cola default, concurrencia 4 |
| worker-reports | 1 | Cola reports, concurrencia 2 |
| beat | Exactamente 1 | Dos instancias duplicarían tareas programadas |
| PostgreSQL 16 | 1 primario + réplica opcional | Servicio gestionado o servidor dedicado |
| Redis 7 | 1 | Con persistencia AOF |
| ClamAV (clamd) | 1 | Firmas actualizadas por freshclam |
| Almacenamiento | Volumen dedicado o S3 compatible | Fuera de la raíz web; cifrado en reposo |

**Servidores Windows.** Celery no tiene soporte oficial en Windows, y ClamAV y WeasyPrint se instalan y mantienen mejor en Linux. Si la infraestructura es Windows Server, todos los componentes de esta tabla corren como contenedores Linux, con Docker sobre WSL2 o en una máquina virtual Linux en Hyper-V; la aplicación no se instala directamente sobre Windows. PostgreSQL puede quedar nativo en Windows si infraestructura lo prefiere.

### 14.2 Variables de entorno

| Variable | Ejemplo | Obligatoria |
| --- | --- | --- |
| DJANGO\_SETTINGS\_MODULE | config.settings.prod | Sí |
| SECRET\_KEY | (aleatoria, 50+ caracteres) | Sí |
| ALLOWED\_HOSTS | mesa.empresa.com.co | Sí |
| CSRF\_TRUSTED\_ORIGINS | https://mesa.empresa.com.co | Sí |
| DATABASE\_URL | postgres://usuario:clave@db:5432/servicedesk | Sí |
| REDIS\_URL | redis://redis:6379/0 | Sí |
| FIELD\_ENCRYPTION\_KEY | (claves Fernet separadas por comas: la primera cifra, todas descifran; para rotar se antepone la nueva) | Sí |
| BLIND\_INDEX\_KEY | (base64 URL-safe de 32+ bytes; clave HMAC de los índices ciegos, no rota) | Sí |
| EMAIL\_URL (SMTP saliente; las credenciales IMAP se guardan cifradas en Mailbox) | — | Sí |
| DEFAULT\_FROM\_EMAIL | soporte@empresa.com.co | Sí |
| STORAGE\_BACKEND, AWS\_\* | filesystem o s3 | Sí |
| CLAMD\_HOST, CLAMD\_PORT | clamav, 3310 | Sí |
| SENTRY\_DSN | — | Recomendada |
| SITE\_URL | https://mesa.empresa.com.co | Sí (enlaces en correos) |

Los secretos se inyectan desde el gestor de secretos del entorno, nunca desde archivos versionados. La aplicación falla al arrancar si falta una variable obligatoria.

### 14.3 Procedimiento de despliegue

1. Confirmar que la imagen pasó el pipeline y fue validada en pruebas.
2. Tomar respaldo puntual de la base de datos.
3. Ejecutar migrate en un contenedor de un solo uso. Las migraciones deben ser compatibles con la versión anterior (expandir, luego contraer en una versión siguiente) para permitir despliegue sin corte.
4. Ejecutar collectstatic (incluido en la imagen) y reiniciar web con despliegue gradual.
5. Reiniciar workers y beat.
6. Prueba de humo: /health/ready, inicio de sesión, creación de un ticket de prueba y correo de prueba al buzón.
7. Si falla: volver a la imagen anterior; la base de datos no requiere reversión por la regla del paso 3.

Carga inicial: comando manage.py bootstrap que crea grupos y permisos, matriz de prioridad, metas SLA, calendario hábil, festivos de Colombia del año en curso y siguiente, códigos de cierre y plantillas de correo. Es idempotente.

### 14.4 Respaldo y recuperación

| Qué | Cómo | Frecuencia | Retención |
| --- | --- | --- | --- |
| PostgreSQL | pgBackRest: completo + archivado continuo de WAL | Completo diario, WAL continuo (cumple RPO 15 min) | 30 días |
| Archivos (anexos, .eml, reportes) | Instantánea del volumen o versionado del bucket | Diaria | 30 días |
| Configuración | Repositorio de infraestructura + gestor de secretos | Con cada cambio | Historial completo |

Restauración probada cada trimestre en un ambiente aislado, midiendo el tiempo contra el RTO de 4 h; el resultado se registra en docs/operacion/restauraciones.md.

### 14.5 Monitoreo

- **/health/live**: el proceso responde. **/health/ready**: base de datos, Redis y almacenamiento disponibles.
- Alertas: error 5xx > 1 % en 5 min, p95 > 800 ms en 15 min, cola mail con más de 100 mensajes pendientes, buzón sin lectura exitosa en 10 min, beat sin ejecutar check\_sla en 5 min, disco > 80 %, respaldo fallido.
- Métricas de Celery con Flower (acceso restringido a Administradores por VPN).

### 14.6 Documentación entregable

| Documento | Ubicación | Audiencia |
| --- | --- | --- |
| README de desarrollo (levantar en local en menos de 15 min con docker compose) | README.md | Desarrolladores |
| Decisiones de arquitectura | docs/adr/ | Desarrolladores |
| Manual de despliegue y variables | docs/operacion/despliegue.md | Infraestructura |
| Runbook de incidentes (buzón caído, cola atascada, restauración) | docs/operacion/runbook.md | Soporte de plataforma |
| Manual de usuario por rol, con capturas | docs/usuario/ | Usuarios finales |
| Matriz de trazabilidad requisito → prueba | Generada en CI desde los IDs de las pruebas | Calidad y auditoría |
| Notas de versión | CHANGELOG.md | Todos |

## 15. Plan de construcción y definición de terminado

Siete fases en orden de dependencia; cada una termina con software desplegado en el ambiente de pruebas y revisado por el Coordinador de la mesa. La estimación orientativa es de 11 sprints de dos semanas para un equipo de tres desarrolladores y un analista de calidad; debe ajustarse en la planeación del sprint 1.

| Fase | Contenido | Requisitos | Sprints (estimado) | Criterio de salida |
| --- | --- | --- | --- | --- |
| F0 Fundaciones | Proyecto, settings por ambiente, Docker, CI, usuario personalizado, core (auditoría, permisos, business\_time, excepciones, logging), plantilla base y navegación | RNF-05, RNF-11, RNF-12 | 1 | Pipeline verde; business\_time con todos sus casos de prueba |
| F1 Usuarios, catálogo y personal | USR, configuración ITIL, PER, comando bootstrap | USR-01 a 06, PER-01 a 05 | 2 | Matriz de permisos probada para los cinco roles |
| F2 Tickets | Modelo, máquina de estados, SLA, anexos con antivirus, vistas de trabajo, hilo, notificaciones | TKT-01 a 11 | 2 | Los flujos de ticket de la sección 6.4 pasan en Playwright |
| F3 Correo | Ingesta IMAP, hilos, anexos, acuses, bandeja de rechazados | MAIL-01 a 09 | 2 | Corpus de 30 .eml procesado sin errores ni duplicados |
| F4 Contratos y agenda | Entidades, contratos, pólizas, modificaciones, hitos, calendario y eventos automáticos | CON-01 a 07, AGE-01 a 05 | 1 | Alertas de vencimiento verificadas con time-machine |
| F5 Tareas, reportes y dashboard | TO-DO con avance y SPI, ocho reportes, doce indicadores | TAR-01 a 08, REP-01 a 06, DSH-01 a 04 | 2 | Cifras del dashboard iguales a las de los reportes |
| F6 Endurecimiento y salida | Pruebas de carga, ZAP, accesibilidad, restauración de respaldo, manuales, capacitación, migración de datos si aplica | RNF-01 a 13 | 1 | Lista de salida a producción completa y aprobada |

### 15.1 Definición de terminado (cada historia)

- [ ] Cumple el criterio de aceptación de su requisito.
- [ ] Pruebas automatizadas con el ID del requisito; cobertura dentro del umbral.
- [ ] Permisos verificados para los cinco roles.
- [ ] Errores manejados con mensaje claro (sección 12) y eventos de auditoría donde aplique.
- [ ] Migraciones compatibles hacia atrás.
- [ ] Pantalla revisada contra los principios de la sección 6 y sin errores de axe-core.
- [ ] Revisión de código aprobada y desplegado en pruebas.
- [ ] Documentación de usuario actualizada si cambia una pantalla.

### 15.2 Lista de salida a producción

- [ ] manage.py check --deploy sin advertencias.
- [ ] Prueba de carga cumple RNF-01.
- [ ] Escaneo ZAP sin hallazgos altos.
- [ ] Restauración de respaldo probada y documentada.
- [ ] Buzón de producción conectado y correo de prueba convertido en ticket.
- [ ] Aviso de privacidad publicado y aprobado por el oficial de protección de datos.
- [ ] Usuarios Administrador y Coordinador con MFA activo.
- [ ] Alertas de monitoreo probadas con una falla simulada.
- [ ] Capacitación de agentes y coordinadores realizada.
- [ ] Plan de reversión acordado y responsables de turno definidos para la primera semana.
