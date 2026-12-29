# Estado y roadmap

Qué está hecho, qué sigue y qué espera. **Leerlo antes de planear cualquier
cosa nueva**, y **actualizarlo en el mismo commit** que termina una orden o que
cambia el plan.

Las razones de cada decisión viven en `CLAUDE.md` (se citan como #N); aquí solo
el estado. El detalle de cada orden (`B*`, `M*`) está en
`docs/PLAN-AUDITORIA-2026-11.md`; lo del sistema de tickets, en el ROADMAP de
cgho-ops.

Última revisión: 2026-12-29 (B12 hecha). La anterior, 2026-12-17 (B13 hecha y vista en el servidor; M5 y M6 probadas con el teléfono, la ventana de la tanda en 5 s y `bandeja` fusionada a `main`).

- [Hecho](#hecho)
- [Por cerrar](#por-cerrar)
- [Siguiente](#siguiente)
- [Hallazgos abiertos](#hallazgos-abiertos)
- [Ideas anotadas (no aprobadas)](#ideas-anotadas-no-aprobadas)
- [Pendientes que bloquean](#pendientes-que-bloquean)

---

## Hecho

### Fases de v1 (`CLAUDE.md`, «Fases»)

| Fase | Qué | Decisiones |
|---|---|---|
| 0 | Reestructuración: fuera los modelos locales de tickets, clientes y departamentos; de Twilio a Cloud API; un solo mecanismo de config; compose sin Postgres ni Redis propios | #1–#4, #12 |
| 1 | Webhook de Cloud API, whitelist y `raw_messages` (deduplicación por `wamid`, 200 rápido) | #10, #11, #15, #18 |
| 2 | Buffer en Redis y extracción con `deepseek-v4-flash`, con título de respaldo y entidades copiadas al pie de la letra | #6, #7, #19 |
| 3 | Conversación: cliente por lista, prioridad por botones y creación del ticket por `/internal`, con bitácora de salida | #5, #8, #9, #14, #16, #20, #21 |
| 4 | Alertas de Meta a un check propio de healthchecks.io | #22 |

### Órdenes del plan de noviembre, en `main`

| Orden | Qué | Cuándo |
|---|---|---|
| B1 | El arranque falla sin secretos; firma con secreto vacío siempre inválida | 2026-11-16 |
| B2 | Títulos de botones y listas dentro del límite de WhatsApp | 2026-11-16 |
| B3 | CI con pruebas, `:latest` solo por tag, imagen sin `--reload` | 2026-11-16 |
| B4 | Defaults de configuración: versión de Graph API, `DEBUG`, Redis con usuario | 2026-11-16 |
| B5 | Llave de idempotencia y candado al crear el ticket (pareja de la O3 de cgho-ops) | 2026-11-24 |
| B6 | Validar las respuestas interactivas contra el paso | 2026-11-16 |
| B9 | `/health` que revisa Postgres y Redis; healthcheck en el compose | 2026-11-16 |
| B10 | Canal de alertas de Meta (healthchecks.io) | 2026-11-16 |
| B11 | Documentación al día | 2026-11-12 |
| B13 | Imagen sin root: el proceso corre como `app` (uid 10001) y `api/tests/` no viaja en la imagen | 2026-12-16 |
| B12 | Foto del contrato `/internal` (copia de la O8 de cgho-ops) y Dependabot por familias | 2026-12-29 |

### Hecho en la rama `bandeja`, sin unir a `main`

Según el plan de esa rama (PR #2): **B7** (deduplicación atómica y mensajes que
no se pierden en un reinicio), **B8** (ventana de reintento; una sesión no pisa
a otra), **M1–M3** (recibir comprobantes, subirlos como borrador a la bandeja de
Finanzas y preguntar cliente y tipo), **M4** (lectura con Claude Haiku,
**apagada**) y las partes 1 y 2 de **M5** (prueba de humo con el sink de Meta).
Todas el 2026-12-08. La parte 3 de M5, la prueba con el teléfono real, pasó el
2026-12-17 en la VM de prueba (con la lectura de Haiku prendida ahí a propósito):
PDF, XML de CFDI, foto de ticket, captura de transferencia, sticker (contesta qué
se acepta), archivo de más de 10 MB (rechazado), tres fotos seguidas (una tanda),
duplicados detectados y un cliente de nombre largo. El host de descarga de Meta
es `lookaside.fbsbx.com` (el default) y su SHA-256 llega en base64; los dos se
confirmaron el 2026-12-10. La prueba de humo pasó completa en la VM (65/65).

De esa prueba, el 2026-12-17: la ventana de la tanda bajó de 15 a 5 s
(`MEDIA_BATCH_SECONDS`), y **M6, la pista de cliente**: lo que el trabajador
escribe con la tanda abierta ya no se vuelve un ticket, es el texto con el que se
busca el cliente, y la pregunta sale directo con la lista (decisión #24).
Probada con el teléfono en la VM con `v0.1.0-rc2` el mismo día (el nombre
escrito enseguida, en el pie, con error de dedo y una foto sola), con la prueba
de humo otra vez en 65/65. `bandeja` se fusionó a `main` después.

## Por cerrar

Lo hace una persona, con el servidor o con el teléfono; no el código.

- **Unir `bandeja` a `main`**, junto con la bandeja del lado de cgho-ops (sus
  F1–F3).
- **Antes del primer despliegue** (plan, «Estado»):
  1. Revisar el `.env` del servidor contra `.env.example`: con B1 el contenedor
     no arranca si falta una variable obligatoria.
  2. Ver correr el workflow en GitHub y empujar el primer tag (`v0.1.0`): con
     B3, `:latest` ya no se mueve con un push a `main`.
  3. Copiar `docker-compose.prod.yml` al servidor y `up -d` a mano (WUD no
     aplica cambios al compose).
  4. Dar de alta el check de alertas en healthchecks.io y poner su URL en
     `ALERTS_HEALTHCHECK_URL` (B10).
- **Con el teléfono real** (disponible desde el 2026-11-12):
  - dos toques rápidos a la misma prioridad dan un ticket y una confirmación
    (B5).

  El nombre largo de B2, la parte 3 de M5 y M6 ya pasaron (2026-12-17, ver Hecho).
- **Con el servidor:** `tickets.source_ref` lleno en lo que crea el bot, ya con
  la 0026 de cgho-ops (B5); `docker compose ps` enseña el contenedor `healthy` y
  el latido de cgho-ops manda `/fail` si se detiene Redis (B9).
  La imagen sin root (B13) ya se vio en el servidor de pruebas con `rc2`
  (2026-12-17): arranca como uid 10001, migra, da `/health` en verde y los
  comprobantes con el teléfono pasan igual que con `rc1`.

## Siguiente

Las órdenes del plan están hechas. Lo que queda:

1. **Subir las dependencias, una familia por sesión.** Casi todo
   `api/requirements*.txt` es de 2024 y Dependabot abre un PR por familia: web
   (FastAPI, uvicorn, pydantic-settings), base de datos (SQLAlchemy, asyncpg,
   psycopg2, Alembic), pruebas con `httpx`, `redis` y `anthropic`. Leer los
   cambios de cada una antes de fusionar; el CI no sale a la red, así que después
   de `httpx`, `redis` o `anthropic` conviene la prueba de humo.
2. **El texto que llega mientras se arma el título** de «Hallazgos abiertos».

## Hallazgos abiertos

Lo que encuentre una revisión y no sea una orden del plan se anota aquí, con su
arreglo si ya está claro.

- ~~**Que toda alerta de Meta notifique**~~ **Hecho el 2026-12-18** (rama
  `claude/nocturna-2026-12-18-alertas`): ping de éxito antes de cada `/fail`,
  decisión #22 y plan (B10) al día. Falta verlo con el check real, junto con
  darlo de alta.

- ~~**Prueba intermitente** de la foto que tarda en leerse~~ **Resuelta el
  2026-12-29: era una carrera real** en `services/media/batch.py`. Al terminar una
  foto, el contador de pendientes se restaba y se borraba en dos pasos; otra que
  entrara en medio perdía su marca y la tanda cerraba sin esperarla. Ahora es un
  solo paso. También se cerró un hueco parecido al cerrar la tanda, que podía
  borrar una foto sin haberla leído.
- **Un texto que llega mientras se arma el título se queda sin atender** (visto
  el 2026-12-29, reproducido). El bloque ya se cerró y el modelo está sacando el
  título; el texto nuevo entra al buffer, pero no arranca otro vigilante porque
  el candado del anterior sigue puesto, y al soltarlo nadie revisa. Si no se
  reinicia el bot, se borra solo a los segundos (queda en `raw_messages`) y el
  trabajador no se entera. `services/media/batch.py` ya hace lo correcto: al
  terminar, si quedó algo, arranca otro vigilante. Falta lo mismo en
  `services/buffer/message_buffer.py`, y leer y borrar el bloque en un solo paso.

## Ideas anotadas (no aprobadas)

- **Sugerir `recur_template_id`** al crear un ticket, cuando esa función exista
  del lado del sistema de tickets; siempre como sugerencia que el trabajador
  confirma (`CLAUDE.md`, v1.5).

## Pendientes que bloquean

No bloquean el resto. Si el trabajo toca una de estas piezas, avisar y avanzar
con lo no bloqueado. Vienen de `CLAUDE.md` («Pendientes que bloquean») y del plan.

| Pendiente | Dónde se resuelve | Qué bloquea |
|---|---|---|
| Formato real de los números de WhatsApp de los trabajadores | Producción | Confirmar la comparación por los últimos 10 dígitos (#18) |
| Verificación de Meta Business Manager (requiere sitio web activo) | Dominio `cghocontadores.mx` | Alta del número definitivo de Cloud API. Las pruebas con teléfono ya no esperan esto |
| Decidir si se usa Cloudflare Tunnel (#17, en revisión) | Diagnóstico del servidor de producción | Nada hoy; si se adopta, DNS de `cghocontadores.mx` en Cloudflare |
| La llave de Anthropic y el aviso de privacidad | Dueño | Encender M4 (en `bandeja`) |
