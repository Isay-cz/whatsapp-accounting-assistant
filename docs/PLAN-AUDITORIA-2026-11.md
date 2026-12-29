# PLAN — Auditoría de noviembre 2026: endurecimiento del bot y comprobantes por WhatsApp

Sale de la auditoría de los dos repos del 2026-11-10. Este documento trae las
órdenes de **este repo**. Las del sistema de tickets, el contrato completo de
`/internal` y el diseño de la bandeja de comprobantes están en el repo hermano:
`cgho-ops/docs/PLAN-AUDITORIA-2026-11.md`. **Si los dos documentos difieren en
el contrato, manda aquel.**

- [0. Cómo usar este plan](#0-cómo-usar-este-plan)
- [1. Endurecimiento (órdenes B1–B13)](#1-endurecimiento)
- [2. Comprobantes por WhatsApp (órdenes M1–M6)](#2-comprobantes-por-whatsapp)

---

## 0. Cómo usar este plan

Está escrito para ejecutarse **una orden por sesión**, también con un modelo
pequeño.

**Antes de empezar una orden**

1. Leer `CLAUDE.md` completo: las decisiones numeradas no se reabren.
2. Leer la orden completa, incluida su sección «No hacer».
3. **Buscar el código por el fragmento citado, no por el número de línea.** Los
   números son de la auditoría (commit `dd2c518`) y se mueven.
4. Si el código no coincide con lo que la orden describe, **parar y preguntar**.

**Cómo correr las pruebas** (README, sección Pruebas):

```bash
docker compose -f docker-compose.test.yml up -d
pip install -r api/requirements-dev.txt
export DATABASE_URL=postgresql://bot_test:bot_test@localhost:55432/bot_test
export REDIS_URL=redis://localhost:56379/1
alembic upgrade head        # desde la raíz del repo: ahí vive alembic.ini
cd api && pytest
```

**Al terminar una orden**

1. Pegar el resultado real de `pytest` en el resumen.
2. Marcar la orden en la tabla de abajo, en el mismo commit.
3. Una decisión nueva va al final de la lista numerada de `CLAUDE.md` (la
   siguiente libre es la #24; la #23 es la idempotencia, B5).
4. Commits pequeños, en español, con el estilo del repo (`fix: …`, `feat: …`,
   `ci: …`).

**Reglas que valen para todas las órdenes**

- No modelar tickets, clientes ni departamentos aquí (decisión #2).
- No acceder a las tablas del sistema de tickets: todo por `/internal`
  (decisión #1).
- El bot corre con **un solo proceso de uvicorn**. Los vigilantes del buffer y
  el poll de la whitelist viven en memoria: no agregar `--workers`.
- Lo marcado **Verificación humana** necesita el teléfono o el servidor: se deja
  anotado como pendiente, no se da por hecho. Desde el 2026-11-12 hay un número
  disponible para pruebas reales.

**Dificultad:** 🟢 acotada y con pruebas automáticas · 🟡 toca despliegue,
esquema o varios archivos · 🔴 requiere sesión supervisada.

| Orden | Qué | Dif. | Depende de | Estado |
|---|---|---|---|---|
| B1 | El arranque falla sin secretos; firma con secreto vacío siempre inválida | 🟢 | — | **Hecha (2026-11-16)** |
| B2 | Títulos de botones y listas dentro del límite de WhatsApp | 🟢 | — | **Hecha (2026-11-16)**; probada con el teléfono (2026-12-17) |
| B3 | CI con pruebas, `:latest` solo por tag, imagen sin `--reload` | 🟡 | — | **Hecha (2026-11-16)**; falta verla correr en GitHub y empujar el primer tag |
| B4 | Defaults de configuración: versión de Graph API, `DEBUG`, Redis con usuario | 🟢 | pareja: O4 de cgho-ops | **Hecha (2026-11-16)** |
| B5 | Llave de idempotencia y candado al crear el ticket | 🟡 | pareja: O3 de cgho-ops | Hecha (2026-11-24) |
| B6 | Validar las respuestas interactivas contra el paso | 🟢 | — | **Hecha (2026-11-16)** |
| B7 | Deduplicación atómica y mensajes que no se pierden en un reinicio | 🟡 | — | Hecha (2026-12-08) |
| B8 | Ventana de reintento tras un fallo; una sesión no pisa a otra | 🟡 | B5 | Hecha (2026-12-08) |
| B9 | `/health` que revisa Postgres y Redis; healthcheck en el compose | 🟢 | — | **Hecha (2026-11-16)** |
| B10 | Canal de alertas de Meta (healthchecks.io, aprobado el 2026-11-12) | 🟢 | — | **Hecha (2026-11-16)**; falta dar de alta el check |
| B11 | Documentación al día | 🟢 | — | **Hecha (2026-11-12)** |
| B12 | Dependencias: Dependabot y foto del contrato | 🟡 | O8 de cgho-ops | **Hecha (2026-12-29)** |
| B13 | Imagen sin root | 🟡 | B3 | **Hecha (2026-12-16)**; vista en el servidor de pruebas con `rc2` (2026-12-17) |
| M1 | Recibir medios: webhook, descarga de Meta y bitácora | 🟡 | B1, B7 | Hecha (2026-12-08); host y forma del SHA confirmados con el teléfono (2026-12-10) |
| M2 | Subir el archivo y crear el borrador en el sistema de tickets | 🟡 | M1, F1 de cgho-ops | Hecha (2026-12-08) |
| M3 | Conversación: cliente y tipo | 🟡 | M2 | Hecha (2026-12-08) |
| M4 | Extracción con Claude Haiku | 🟡 | M2 | Hecha (2026-12-08), apagada; encenderla espera la llave y el aviso de privacidad |
| M5 | Prueba de humo con medios y con el teléfono real | 🟡 | M3, M4 | **Hecha**: partes 1 y 2 (2026-12-08), parte 3 con el teléfono y prueba de humo en la VM, 65/65 (2026-12-17) |
| M6 | Pista de cliente: el nombre escrito con la tanda abierta | 🟡 | M3 | **Hecha y probada con el teléfono (2026-12-17)** |

Orden sugerido: B1, B2, B4, B6, B9, B10 (rápidas) → B3 → B5 → B7 → B8 →
M1…M5 → B12, B13.

**Estado al 2026-12-08.** Hechas las rápidas, B3, B5 (con la O3 de
cgho-ops, también hecha), B7, B8, M1, M2, M3 y M4 (apagada: encenderla espera la
llave de Anthropic y el aviso de privacidad) y las partes 1 y 2 de M5 (el sink y la
prueba de humo del comprobante); falta la parte 3, la prueba con el teléfono. Lo que cada orden hecha dejó para verificar con el servidor o el
teléfono está en su apartado («Verificación humana»), y junto:

1. Revisar el `.env` del servidor contra `.env.example` **antes** de desplegar:
   con B1 el contenedor no arranca si falta una variable obligatoria.
2. Ver correr el workflow en GitHub y empujar el primer tag (`v0.1.0`): con B3,
   `:latest` ya no se mueve con un push a `main`.
3. Copiar `docker-compose.prod.yml` al servidor y `up -d` a mano (WUD no
   aplica cambios al compose): trae el healthcheck, `ALERTS_HEALTHCHECK_URL` y
   la versión de Graph API.
4. Dar de alta el check de alertas en healthchecks.io (B10).
5. Con el teléfono: un cliente de nombre largo en la lista (B2).

---

## 1. Endurecimiento

### B1 — El arranque falla sin secretos 🟢

**Por qué.** `api/config.py` deja `meta_app_secret` en `""` por default.
`verify_meta_signature` calcula el HMAC con esa llave vacía, que cualquiera
puede reproducir: la firma del webhook se puede falsificar. Nada avisa.

**Cambios.**

1. `api/config.py`: un `model_validator(mode="after")` que lance `ValueError`
   con un mensaje claro si alguno de estos está vacío o es un marcador
   (`changeme`, `placeholder`, `xxx`): `meta_app_secret`, `meta_verify_token`,
   `meta_access_token`, `meta_phone_number_id`, `internal_api_token`,
   `ticket_system_base_url`. `deepseek_api_key` puede ir vacío (la extracción
   degrada al título de respaldo, decisión #7): solo un aviso en el log.
2. `api/core/security.py`, `verify_meta_signature`: devolver `False` si
   `app_secret` está vacío, antes de calcular nada.
3. `api/routes/webhook.py`, `verify_webhook`: comparar el token con
   `hmac.compare_digest` y rechazar si el token recibido está vacío.
4. `.env.example` y `docker-compose.prod.yml`: quitar el comentario que sugiere
   valores provisionales para `META_*`; decir que el arranque falla sin ellos.

**Pruebas.** En `tests/test_security.py`: secreto vacío → `False` aunque la
firma «coincida». Archivo nuevo `tests/test_config.py`: construir `Settings()`
(no `get_settings()`, que está en caché) con `META_APP_SECRET` vacío →
`ValueError`; con todo puesto → pasa. `conftest.py` ya define los valores de
prueba; revisar que ninguno caiga en la lista de marcadores.

**Hecho cuando.** La suite pasa y `docker compose up` con un `.env` sin
`META_APP_SECRET` muere con el mensaje nuevo.

**Al ejecutarla (2026-11-16).** Comprobado arrancando el proceso con
`META_APP_SECRET` vacío: muere con «Faltan variables obligatorias…». Como
`db/migrations/env.py` importaba `database` (que construye `Settings`), migrar
habría empezado a exigir también los secretos de Meta: la `Base` declarativa
pasó a `api/models/base.py` y Alembic vuelve a necesitar solo `DATABASE_URL`.
`conftest.py` define ahora `META_ACCESS_TOKEN` y `META_PHONE_NUMBER_ID`.

**Verificación humana pendiente.** En la VM: `docker compose up` con un `.env`
sin `META_APP_SECRET` deja el contenedor reiniciándose con ese mensaje en el
log. Antes de desplegar esta versión, revisar que el `.env` del servidor tenga
las seis variables: un valor vacío que hoy pasa inadvertido tumbaría el bot.

### B2 — Títulos dentro del límite de WhatsApp 🟢

**Por qué.** `orchestrator.py` manda el nombre del cliente tal cual como título
(`{"id": r.id, "title": r.name}`). Según la documentación de Meta, el título de
un botón admite 20 caracteres y el de una fila de lista, 24. Con un nombre más
largo Meta rechaza el mensaje, la tarea muere y el trabajador no recibe nada.
`scripts/meta_sink.py` no valida longitudes, por eso no se ha visto.

**No es un caso raro.** En la lista real de clientes del despacho (132 al
2026-11-12), 71 nombres pasan de 24 caracteres y 99 pasan de 20: más de la
mitad no cabría como título de una fila.

**Cambios.**

1. `api/services/meta/client.py`: constantes `BUTTON_TITLE_MAX = 20`,
   `LIST_ROW_TITLE_MAX = 24`, `LIST_ROW_DESCRIPTION_MAX = 72`. `send_list`
   acepta `description` opcional por fila. `send_buttons` y `send_list` lanzan
   `ValueError` si un título pasa del límite: que falle en las pruebas y no en
   Meta.
2. `api/services/conversation/orchestrator.py`, `_handle_client_reply`: las
   coincidencias de cliente van **siempre** por lista. El título es el nombre
   recortado a 24 (con «…» si se recortó) y la descripción, el nombre completo
   recortado a 72. La prioridad sigue por botones.
3. Actualizar las pruebas que esperaban botones con pocas coincidencias
   (`test_full_happy_path_single_client_match` y vecinas en
   `tests/test_conversation_flow.py` y `tests/test_ticket_lifecycle.py`).

**Pruebas nuevas.** Cliente de 60 caracteres → título de 24 que termina en «…» y
descripción con el nombre completo. `send_list` con título de 25 → `ValueError`.

**Verificación humana.** Con el teléfono: un cliente de nombre largo aparece en
la lista y se puede elegir. Confirmar de paso los límites reales de Meta.

**Al ejecutarla (2026-11-16).** Una diferencia con lo escrito arriba: la
descripción solo va cuando el título **se recortó**. Con un nombre que cabe,
repetirlo debajo de sí mismo era ruido en cada fila. La prueba con el teléfono
sigue pendiente; si Meta cuenta distinto, los tres límites son constantes en
`services/meta/client.py`.

### B3 — CI con pruebas y despliegue por tag 🟡

**Por qué.** `.github/workflows/build-and-push.yml` publica `:latest` en cada
push a `main` sin correr una sola prueba; `docker-compose.prod.yml` vigila
`:latest` con WUD y el entrypoint migra solo. Es el problema que el sistema de
tickets ya cerró (su decisión #42). Además `api/Dockerfile` termina en
`--reload`, y el compose de producción usa ese `CMD`.

**Cambios.**

1. Workflow: un job `tests` con servicios `postgres:16-alpine` y
   `redis:7-alpine`, que instala `api/requirements-dev.txt`, migra y corre
   `pytest`. `build-and-push` lleva `needs: [tests]`.
2. Etiquetas como en `cgho-ops/.github/workflows/ci.yml`: push a `main` →
   `:main` y `:<sha>`; tag `v*` sin guion → versión y `:latest`. Disparar también
   con `tags: ["v*"]` y en `pull_request` (solo pruebas).
3. `api/Dockerfile`: `CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]`
   y `pip install --no-cache-dir`. El `--reload` se queda donde ya está, en el
   `command` de `docker-compose.yml` de desarrollo.
4. `README.md`: sección «Desplegar» (empujar un tag `v*`; WUD lo aplica de
   madrugada) y «Volver atrás» (fijar el tag y `wud.watch=false`).
5. Quitar el `TODO` viejo de `docker-compose.prod.yml` sobre el nombre de la
   imagen.

**No hacer.** No agregar `--workers`.

**Verificación humana.** Después de fusionar, `:latest` ya no se mueve sola: hay
que empujar el primer tag (`v0.1.0`) para desplegar.

**Al ejecutarla (2026-11-16).** Los pasos del job `tests` se corrieron a mano
en el mismo orden y con las mismas dos variables, sobre una base vacía: migra
desde cero y pasan las 128 pruebas. El workflow en sí **no se ha visto correr
en GitHub** (no hay forma de ejecutarlo fuera de ahí): revisar la primera
corrida. Usa las mismas versiones de las actions que el CI de cgho-ops.

### B4 — Defaults de configuración 🟢

1. `docker-compose.yml` y `docker-compose.prod.yml` inyectan
   `META_API_VERSION: ${META_API_VERSION:-v21.0}`, que le gana al `v26.0` de
   `config.py`. Dejar `v26.0` en los dos, y quitar el default `"v21.0"` del
   constructor de `MetaClient`.
2. `.env.example`: `DEBUG=false`.
3. `api/database.py`: `echo=settings.debug` imprime cada sentencia SQL con sus
   parámetros, es decir, el texto de los mensajes. Separarlo en un ajuste propio
   (`sql_echo`, default `False`).
4. `.env.example`: documentar la forma nueva de `REDIS_URL` cuando el sistema de
   tickets active usuarios en Redis (su orden O4):
   `redis://bot:<contraseña>@redis:6379/1`. El usuario `bot` solo puede tocar
   llaves `bot:*`; todas las de este repo ya llevan ese prefijo
   (`services/buffer/keys.py`). `scripts/smoke_test.py` lee Redis: revisar que
   use esas credenciales.

**Al ejecutarla (2026-11-16).** La suite estaba en rojo desde que el default
subió a `v26.0` (`dd2c518`): `tests/test_ticket_lifecycle.py` tenía `v21.0`
escrito a mano en la URL de Graph API y fallaban sus nueve pruebas; como el CI
no corre pruebas (B3), nadie lo vio. Ahora la URL sale de la configuración.
`SQL_ECHO` solo lo inyecta el compose de desarrollo. `scripts/smoke_test.py`
ya entra a Redis con el usuario y la contraseña del `REDIS_URL` del bot (la
contraseña por `REDISCLI_AUTH`, fuera de los argumentos); sin usuarios en
Redis se comporta como antes. De paso: las instrucciones de pruebas decían
correr `alembic` desde `api/`, donde no hay `alembic.ini`.

### B5 — Llave de idempotencia y candado 🟡

**Por qué.** Se pueden crear dos tickets del mismo bloque: con doble toque del
botón, cuando el vencimiento de prioridad coincide con el toque, o cuando el
`POST` tarda más de 10 s y el servidor sí lo creó (se registra «falló» y el
reintento crea otro).

**Cambios.**

1. `on_buffer_close`: agregar `"attempt_id": str(uuid.uuid4())` al estado de la
   sesión. Una sesión escrita por una versión anterior no lo trae: `_finish` lo
   genera y lo guarda antes de llamar.
2. `TicketSystemClient.create_ticket`: parámetro `idempotency_key`, que se manda
   como cabecera `Idempotency-Key`. Aceptar `200` y `201` como éxito (`200`
   significa «ya existía, aquí está»).
3. `_finish`: tomar un candado en Redis al entrar
   (`SET bot:locks:finish:{phone} 1 NX EX 30`) y soltarlo en `finally`. Si no se
   obtiene, salir sin hacer nada: otra ejecución ya está creando ese ticket.

**Pruebas nuevas.** Dos `_finish` simultáneos → una sola llamada a
`create_ticket`. Reintento tras un fallo → misma `Idempotency-Key`. Respuesta
`200` → se confirma al trabajador con ese número de ticket.

**Compatibilidad.** Un servidor que todavía no entiende la cabecera la ignora:
esta orden se puede desplegar antes o después de su pareja.

**Al ejecutarla (2026-11-24).** Decisión #23. Dos precisiones, decididas con
el dueño al ejecutarla. **Ya con el candado, `_finish` vuelve a leer la
sesión** y sale si ya no existe, cambió de paso o es de otro bloque: el toque
que toma el candado justo cuando el primero lo suelta trae el estado de antes, y
sin la relectura repetía «Ticket #N creado» y su renglón en la bitácora (la
llave ya evitaba el segundo ticket). El cuerpo de `_finish` pasó a
`_create_ticket`. Y del otro lado, **una llave que ya usó otro `created_by` es
`422`** (decisión #70 de cgho-ops): para el bot es una falla más, con su aviso y
sus botones. `create_ticket` acepta explícitamente `200` y `201`; cualquier otro
2xx se trata como falla. Pruebas nuevas en `test_conversation_flow.py` (llave por
bloque, dos toques a la vez, el toque tardío, vencimiento y toque a la vez,
reintento con la misma llave, sesión vieja sin llave) y
`tests/test_ticket_system_client.py` (`200` y `201`, la cabecera, sin llave sin
cabecera, `422` es falla). La aserción del camino feliz que nombra los
argumentos de `create_ticket` ganó `idempotency_key=ANY`.

**Verificación humana (pendiente).** Con el teléfono: dos toques rápidos a la
misma prioridad → un ticket y una confirmación. Con el servidor ya en la 0026 de
cgho-ops: `tickets.source_ref` lleno en lo que crea el bot.

### B6 — Validar las respuestas interactivas 🟢

**Por qué.** `handle_interactive_reply` usa el `reply_id` sin revisarlo. Si el
trabajador toca un botón de prioridad viejo mientras se espera el cliente, queda
`client_id = "alta"` y cada reintento da 422.

**Cambios.**

1. Al mandar la lista de clientes, guardar en la sesión los ids ofrecidos
   (`client_options`). Para no reiniciar el vencimiento de la sesión, agregar
   `session.update_session(...)`, que reescribe con `KEEPTTL`.
2. En `STEP_AWAITING_CLIENT`: aceptar solo `NO_CLIENT_OPTION_ID` o un id de
   `client_options`. En `STEP_AWAITING_PRIORITY`: solo un valor de `Priority`.
3. Lo que no corresponda se ignora, con una línea en el log.

**Pruebas nuevas.** Botón de prioridad durante la espera de cliente → la sesión
no cambia. Id de cliente que no se ofreció → se ignora.

**Al ejecutarla (2026-11-16).** Dos precisiones. `client_options` **se
acumula**: si el trabajador escribe otro nombre, la primera lista sigue en su
chat y escoger de ella es válido. Y antes de anotar las opciones la sesión se
vuelve a leer: la búsqueda sale a la red, y si la espera de cliente vencía
mientras tanto, reescribir el estado de antes regresaba el flujo a un paso sin
vigilante (el bloque se habría perdido). `update_session` usa `XX` además de
`KEEPTTL`, para no revivir sin vencimiento una sesión que ya expiró.

### B7 — Deduplicación atómica y mensajes que no se pierden 🟡

**Por qué.** `_handle_messages` hace `SELECT` y luego `INSERT`: dos entregas
simultáneas del mismo `wamid` terminan en 500. Y el mensaje se marca como visto
(commit) **antes** de procesarse: si el proceso cae entre el commit y la tarea
en segundo plano, el reintento de Meta se descarta y el mensaje nunca entra al
buffer.

**Cambios.**

1. Insertar con `INSERT … ON CONFLICT (wamid) DO NOTHING RETURNING id`. Sin fila
   devuelta, es un duplicado: se salta.
2. Migración: `raw_messages.processed_at TIMESTAMPTZ NULL`. Se llena al terminar
   `_process_message`.
3. Al arrancar (`lifespan`, después de recuperar los vigilantes): reprocesar las
   filas con `processed_at IS NULL` de la última hora, en orden de llegada,
   desde su `payload` guardado.
4. Como un mensaje puede entrar dos veces al buffer (caída después de
   bufferizar y antes de marcar), quitar `wamid` repetidos al cerrar el bloque.

**Pruebas nuevas.** Mismo `wamid` dos veces a la vez → 200 las dos y una sola
fila. Fila sin `processed_at` al arrancar → se reprocesa y queda marcada. Bloque
con un `wamid` repetido → el texto aparece una vez en la descripción.

**Hecha el 2026-12-08** (migración `f3d9b2c7a481`, `services/inbox.py`,
pruebas en `tests/test_inbox.py` y en `test_conversation_flow.py`). Lo que se
decidió al hacerla:

- Las filas que ya existían se dan por procesadas (`processed_at =
  received_at`): sin eso, el primer arranque tras desplegar reprocesaría los
  mensajes de la última hora.
- Un mensaje sin marcar de hace más de una hora no se reprocesa (su buffer y
  su sesión ya vencieron): solo se cuenta en el log.
- Si falla el manejo, la fila se queda sin marcar y el siguiente arranque la
  reintenta; un error al reprocesar un mensaje no detiene a los demás ni el
  arranque.
- La prueba de concurrencia hace lenta la consulta de la whitelist con
  `pg_sleep` para que las dos entregas se crucen de verdad; con el webhook
  anterior da 500.
- `ticket_creations.created_at` quedó `NOT NULL` en la misma migración;
  `workers.role` se deja (decisión del dueño del repo, 2026-12-08).

**Anotado el 2026-11-16, para la migración de esta orden.** `alembic check`
enseña una diferencia entre el modelo y la base: `ticket_creations.created_at`
es `NOT NULL` en el modelo y admite nulos en la base (la migración
`c2f81a4d6e70` la creó con `nullable=True`). Nunca hay nulos, porque tiene
default; conviene cerrarla con un `SET NOT NULL` en la misma migración que
agrega `processed_at`. Y `workers.role` no la escribe ni la lee nadie desde
que la whitelist llega por el poll (decisión #15): se puede retirar ahí mismo
o dejarla; no estorba.

### B8 — Ventana de reintento y sesiones que no se pisan 🟡

**Por qué.** Tras un fallo de creación la sesión se renueva por 90 s sin
vigilante: si el trabajador no toca en ese tiempo, el bloque se pierde en
silencio, contra la intención de la decisión #21. Y `on_buffer_close`
sobrescribe cualquier sesión en curso.

**Cambios.**

1. Paso nuevo `STEP_AWAITING_RETRY`: la sesión dura
   `creation_retry_window_seconds` (default 900). Un toque de prioridad
   reintenta. Al vencer **no se reintenta solo** (decisión #21): se avisa al
   trabajador que no se pudo crear y que avise a un administrador, y se cierra
   la sesión. El intento ya quedó en `ticket_creations` como `failed`.
2. `on_buffer_close` con una sesión activa: posponer el cierre 15 s (volver a
   poner el marcador del buffer) hasta ocho veces. Si la sesión sigue ahí,
   registrar el bloque anterior como `failed` con el error «sesión reemplazada»
   y continuar con el nuevo.

**Pruebas nuevas.** Fallo y luego toque a los 5 min → se crea. Fallo y
vencimiento → mensaje al trabajador y sesión cerrada, sin segunda llamada al
sistema de tickets. Buffer que cierra con sesión activa → no la sobrescribe.

**Hecha el 2026-12-08** (pruebas en `test_conversation_flow.py`,
`test_buffer.py` y `test_session.py`). Lo que se decidió al hacerla:

- Un segundo fallo abre otra ventana completa. Para eso, un vigilante de
  sesión que despierta y encuentra la sesión renovada **en el mismo paso**
  sigue esperando lo que le queda (antes disparaba con la ventana vieja).
- El vencimiento y el reemplazo toman el candado de `_finish`
  (`bot:locks:finish:{phone}`): un toque que justo está reintentando se deja
  terminar.
- La espera del buffer la decide el orquestador (`session_in_progress`); el
  buffer solo sabe posponer. Un mensaje nuevo durante la espera sigue
  reiniciando la ventana del bloque.
- Al reemplazar una sesión **se le avisa al trabajador** (el plan solo pedía
  registrarla): perder un bloque en silencio es justo lo que esta orden
  arregla. Si aún no había prioridad, la bitácora anota la que se habría
  puesto por default (`media`); una sesión ya en reintento no se registra dos
  veces.
- Sin migración: todo vive en Redis y en la bitácora que ya existía.

### B9 — `/health` de verdad 🟢

`main.py` responde `{"status": "ok"}` sin tocar nada, y es lo que vigila el
latido del sistema de tickets. Hacer que ejecute `SELECT 1` y un `PING` a Redis,
y responda 503 si alguno falla, sin detalle en la respuesta (es pública detrás
del proxy). Agregar al compose de producción un healthcheck con Python, porque
la imagen `slim` no trae `curl`:

```yaml
healthcheck:
  test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]
  interval: 15s
  timeout: 5s
  retries: 5
  start_period: 30s
```

**Al ejecutarla (2026-11-16).** La comprobación completa tiene un tope de 3 s
(menor que el del healthcheck y que el del latido): un Postgres que acepta la
conexión y no contesta se ve como caído. Probado con un proceso real: 200 con
todo arriba y 503 `{"status": "unavailable"}` al apagar Redis, y el comando
del healthcheck sale con error en ese caso. **Verificación humana pendiente:**
en la VM, `docker compose ps` enseña el contenedor `healthy`, y el latido
`BOT_HEARTBEAT_HEALTHCHECK_URL` de cgho-ops manda `/fail` si se detiene Redis.

### B10 — Canal de alertas de Meta 🟢

**Qué es.** Además de mensajes, Meta manda al mismo webhook avisos sobre la
cuenta: que restringió o suspendió la cuenta (`account_update`), que bajó el
límite de mensajes del número (`phone_number_quality_update`) o que cambió algo
de seguridad (`security`). `routes/webhook.py` ya los separa y los pasa a
`services/alerts/`, pero ese módulo solo escribe en el log del contenedor. Si
Meta restringe el número, el bot deja de funcionar y nadie se entera hasta que
alguien nota que no contesta.

**Decidido (dueño, 2026-11-12).** Usar healthchecks.io, que el sistema de
tickets ya usa para sus latidos (su decisión #43): un check propio, y el bot le
manda un `POST` a `<URL>/fail` con el aviso en el cuerpo.
healthchecks.io notifica por los canales que ya estén configurados ahí. No
agrega proveedor, cuenta ni dependencia.

**Cambios.** `HealthchecksAlertNotifier` detrás del protocolo `AlertNotifier`
que ya existe; se usa si `ALERTS_HEALTHCHECK_URL` está definida y si no, sigue
el de log. Nunca lanza: un fallo al avisar se registra y el webhook responde
200 igual (decisión #11). Al implementarlo, escribir la decisión en `CLAUDE.md`
(la siguiente libre) y quitar la fila de pendientes.

**Al ejecutarla (2026-11-16).** Es la decisión #22 de `CLAUDE.md`. Además de
lo escrito: las alertas salen como tarea en segundo plano (antes se esperaban
dentro de la petición, y un healthchecks.io lento habría retrasado el 200 a
Meta), y el mensaje de error no lleva la URL del check.

**Verificación humana pendiente.** Dar de alta en healthchecks.io un check
propio, con el periodo y la gracia al máximo (no recibe pings periódicos, solo
fallas), y poner su URL en `ALERTS_HEALTHCHECK_URL` del `.env` del servidor.

**Decidido el 2026-12-15 y hecho el 2026-12-18.** healthchecks.io solo
notifica cuando un check pasa de verde a rojo: tras la primera alerta el check
se quedaba en rojo, y una segunda no notificaba hasta regresarlo a verde a mano.
Isai aprobó la alternativa: el bot manda un ping de éxito a la URL del check
antes de cada `/fail` (`services/alerts/notifier.py`), así que toda alerta
notifica; si el ping de éxito falla, el `/fail` sale igual. Al dar de alta el
check, apagar en sus canales el aviso de subida («up»): cada alerta después de
la primera pasa un instante por verde. Falta verlo con el check real: dos
alertas seguidas tienen que llegar las dos.

### B11 — Documentación al día 🟢 — hecha el 2026-11-12

- `CLAUDE.md` describía un servicio `cloudflared` y un `cloudflared/config.yml`
  que no existen. Ahora dice lo que hay: el webhook entra por el Caddy de
  cgho-ops, y Cloudflare Tunnel queda **en revisión** dentro de la decisión #17,
  con el criterio para decidirlo. La estructura del repositorio ya es la real.
- `docs/bot-diseno-flujo-cliente.md` queda marcado como diseño inicial, con lo
  que cambió corregido: el cliente siempre se pregunta (decisión #5) y el buffer
  vive en Redis.
- `README.md`: las migraciones corren solas, el alta de trabajadores es desde el
  sistema de tickets (decisión #15), el diagrama dice `POST /internal/tickets` y
  la URL del webhook lleva el prefijo `/bot`.
- Comentarios de `docker-compose.yml`, `docker-compose.prod.yml` y
  `scripts/README.md` que daban el túnel por hecho.

Quedaba para sus órdenes, porque no era solo texto: el comentario de
`docker-compose.prod.yml` que sugería valores provisionales para `META_*`
(quitado con B1) y el `TODO` del nombre de la imagen (B3).

### B12 — Dependabot y foto del contrato 🟡

1. `.github/dependabot.yml`: `pip` en `/api`, `docker` en `/api`,
   `github-actions` en `/`, semanal y agrupando las menores.
   `api/requirements.txt` fija versiones de 2024: la primera tanda va a ser
   grande; subirlas de a una familia por PR.
2. Copiar `docs/contracts/internal-openapi.json` del sistema de tickets (su
   orden O8) a `api/tests/contract/`. Una prueba comprueba que cada campo que
   usan `ClientSearchResult`, `CreatedTicket` y `WorkerSync` existe en ese
   esquema, y que lo que manda `create_ticket` coincide con lo que el esquema
   acepta.

**Hecha el 2026-12-29.** Distinto de lo escrito:

- La foto está en `cgho-ops/backend/tests/contract/internal-openapi.json`, no en
  `docs/contracts/`. La copia de aquí es idéntica y no se edita.
- La orden es anterior a la bandeja: `tests/test_internal_contract.py` cubre
  también la subida del archivo y el borrador, con y sin lectura del comprobante.
  Los cuerpos se capturan del cliente de verdad, no se escriben a mano.
- Dependabot agrupa por familias y no «las menores»: casi todo sube de golpe y
  así se revisa una familia a la vez. `httpx` va con las pruebas porque
  `pytest-httpx` fija su versión. Python se sube a mano, con el del CI.

**Límite:** la copia se trae a mano. Si cgho-ops cambia el contrato y nadie la
copia, aquí todo sigue en verde; el aviso sale en el CI de allá. Tampoco ve el
comportamiento (códigos de error, topes, idempotencia): eso sigue en la prueba de
humo y en las `live`.

### B13 — Imagen sin root 🟡

`api/Dockerfile`: crear un usuario sin privilegios y terminar con `USER`.
Comprobar que `entrypoint.sh` (que corre `alembic upgrade head`) no necesita
escribir en disco. Agregar `api/tests/` al `.dockerignore`: en desarrollo llegan
por el bind mount.

**Hecha el 2026-12-16.** La imagen corre como `app` (uid 10001, sin shell ni
home); el código sigue siendo de root, así que el proceso no puede reescribirlo.
`PYTHONDONTWRITEBYTECODE=1` evita que Python intente escribir `.pyc` junto al
código. Comprobado con la imagen construida: `entrypoint.sh` migra una base
vacía, `/health` responde, el healthcheck del compose pasa, `/app/tests` no
existe y escribir en `/app` falla con «Permission denied». También arranca con
el bind mount y `--reload` de `docker-compose.yml`. Nada del bot escribe en
disco hoy, tampoco lo de `bandeja` (M1 descarga los medios a memoria).

**Verificación humana hecha el 2026-12-17** con `v0.1.0-rc2` en la VM de pruebas:
corre como uid 10001, migra, `/health` en verde y los comprobantes con el
teléfono pasan. Lo único que rompió fue la prueba de humo, que sacaba el PDF de
ejemplo de `tests/` dentro de la imagen; ahora vive en `scripts/`.

---

## 2. Comprobantes por WhatsApp

Diseño completo, decisiones y contrato en `cgho-ops/docs/PLAN-AUDITORIA-2026-11.md`
§2. Aquí, lo que le toca al bot. Entra con su decisión escrita en `CLAUDE.md` (la
siguiente libre) al implementarse.

### 2.1 Resumen del flujo

1. Llega un mensaje `image` o `document` de un trabajador de la whitelist.
2. El bot pide a Meta los datos del archivo, lo baja en memoria y lo sube al
   sistema de tickets. No guarda archivos.
3. Si la extracción está encendida, Claude Haiku lee el comprobante y devuelve
   un JSON con monto, fecha, concepto y referencia.
4. El bot resume lo que detectó y pregunta el cliente (igual que en tickets) y
   el tipo: «Cobro a cliente», «Pago o gasto», «No sé».
5. Crea el borrador en el sistema de tickets y confirma con su número.

Finanzas lo revisa y lo aprueba desde la web. El bot nunca registra dinero.

### 2.2 Decisiones que le tocan al bot

| | Decisión |
|---|---|
| I4 | **El cliente se pregunta**, como en tickets (decisión #5). El nombre que el modelo lea en el comprobante viaja como dato informativo, nunca asigna |
| I6 | **Proveedor: Claude Haiku 5.5** (`claude-haiku-5-5`), detrás de una interfaz, con `VISION_PROVIDER=none` para apagar la extracción y seguir capturando |
| I7 | **Sin etapa de OCR.** Un XML de CFDI no pasa por ningún modelo: lo lee la pantalla de Finanzas |
| I9 | **El bot no guarda archivos.** El archivo va en memoria, con tope, de Meta al sistema de tickets |
| — | **La extracción nunca bloquea** (espíritu de la decisión #7): si falla, tarda o el modelo rehúsa, el borrador se crea sin datos sugeridos |
| — | **Si nadie contesta, el borrador se crea igual**, sin cliente y con tipo `desconocido`. Es un borrador: lo revisa una persona |

### 2.3 Contrato que consume

Copia del de `cgho-ops`; si difieren, manda aquel.

- `PUT /internal/finance/intake-files` (sin `?filename=`: el nombre va en el
  borrador; cgho-ops lo quitó al hacer F1, 2026-12-08): cuerpo crudo →
  `{ "sha256", "size_bytes", "content_type" }`. `413` si pasa del tope, `422` si
  el tipo no se acepta.
- `POST /internal/finance/intakes`: `source` (`"whatsapp"`), `external_ref` (el
  `wamid`), `submitted_by` (`Worker.external_user_id`), `client_id`,
  `kind_hint` (`cobro` / `pago` / `desconocido`), `file` (`sha256`, `filename`),
  `caption`, `extraction` →
  `{ "id", "intake_number", "possible_duplicate" }`. `201` si lo creó, `200` si
  ya existía con ese `wamid` (de la misma persona; de otra, `422`).
- **F1 de cgho-ops ya está hecha** (2026-12-08, en la rama `bandeja` de ese
  repo, sin desplegar). Lo que la lectura traiga mal (monto, fecha, un valor
  fuera de catálogo) el servidor lo guarda vacío con un aviso; una llave fuera
  del contrato o un monto numérico es `422`. Contrato vigente en
  `cgho-ops/docs/INTEGRACION-BOT-WHATSAPP.md`.

Forma de `extraction`:

```json
{
  "schema_version": 1,
  "document_type": "transferencia | deposito | ticket_compra | factura | otro | ilegible",
  "amount": "12500.00",
  "date": "2026-11-05",
  "concept": "string | null",
  "reference": "string | null",
  "counterparty": { "name": null, "rfc": null, "bank": null, "account_last4": null },
  "direction_hint": "entrada | salida | null",
  "confidence": { "amount": "alta | media | baja", "date": "alta | media | baja" },
  "warnings": [],
  "extractor": { "provider": "anthropic", "model": "claude-haiku-5-5", "method": "vision" }
}
```

El monto es **texto** con dos decimales. Nunca `float`.

### 2.4 Órdenes

#### M1 — Recibir medios 🟡

**Cambios.**

1. `routes/webhook.py`: hoy `_process_message` registra «Tipo de mensaje sin
   manejar» para todo lo que no es texto o interactivo. Agregar la rama
   `image` / `document`. Parseo defensivo siempre (`.get()`): de
   `message["image"]` o `message["document"]` salen `id`, `mime_type`, `sha256`,
   `caption` y, en documentos, `filename`. `_message_body` devuelve el `caption`
   para estos tipos.
2. `services/meta/client.py`:
   - `get_media_info(media_id)` → `GET {base}/{version}/{media_id}` con el token;
     devuelve `url`, `mime_type`, `sha256`, `file_size`.
   - `download_media(url, max_bytes)` → baja en streaming y corta si pasa del
     tope. **Antes de mandar el token, comprobar que la URL es `https` y que su
     host está en `meta_media_allowed_hosts`** (ajuste nuevo; confirmar el host
     real con un mensaje de prueba). El token viaja en esa petición: no se le
     manda a cualquier dirección.
   - Comparar el SHA-256 de lo bajado con el que dijo Meta.
3. Rechazar antes de bajar si `file_size` pasa de `media_max_bytes` (default
   10 MB, igual que el tope del sistema de tickets) o si `mime_type` no es JPG,
   PNG, PDF o XML. Contestar al trabajador qué se acepta. Un sticker (`webp`)
   cae aquí.
4. Tabla nueva `media_intakes` y su migración: bitácora de salida, con el mismo
   criterio que `ticket_creations` (decisión #20).

   | Columna | Notas |
   |---|---|
   | `id` UUID PK | |
   | `worker_id` FK → workers | |
   | `raw_message_id` FK → raw_messages, `UNIQUE` | Un mensaje, un intento |
   | `media_id` | El id de Meta. Meta conserva el archivo 30 días: permite reintentar |
   | `mime_type`, `sha256`, `size_bytes` | |
   | `status` | `received` / `uploaded` / `submitted` / `failed` / `rejected` |
   | `extraction` JSONB NULL | Lo que se mandó |
   | `client_id`, `kind_hint` | Lo que contestó el trabajador |
   | `external_intake_id`, `intake_number` | Lo que devolvió el sistema de tickets |
   | `error` | |
   | `created_at` | |

5. Límite por trabajador: un contador en Redis (`bot:media:rate:{phone}:{hora}`)
   con `media_max_per_hour` (default 20). Pasado el límite, se contesta que
   espere. Acota el costo del modelo y el disco del otro lado.

**Pruebas.** Payloads nuevos en `tests/fixtures/webhook_payloads/` (imagen con y
sin `caption`, documento PDF, sticker). Host fuera de la lista → no se baja y no
se manda el token. Archivo más grande que el tope → se corta. SHA distinto →
`failed`. Reintento de Meta con el mismo `wamid` → un solo intento.

**No hacer.** No escribir el archivo a disco ni guardarlo en `bot_db`.

**Hecha el 2026-12-08** (decisión #24; `services/media/`, migración
`a8c41e9d2b67`, `get_media_info` y `download_media` en `services/meta/client.py`,
pruebas en `test_media_receiver.py`, `test_meta_media.py` y
`test_webhook_dispatcher.py`). Lo que se decidió al hacerla:

- **Las revisiones van de la más barata a la más cara**: ya atendido, límite
  por hora, tipo del mensaje, datos en Meta (tipo y tamaño antes de bajar) y
  la descarga. Lo que se va a rechazar no le pide nada a Meta.
- **Stickers, audios y videos también pasan por el receptor**, para
  contestarle al trabajador qué se acepta: Meta manda el sticker como tipo
  `sticker`, no como `image`, así que la revisión por tipo de mensaje no lo
  habría visto.
- **El límite por hora avisa una sola vez** (al pasarlo); lo demás se registra
  como `rejected` sin contestar, para no responder foto por foto.
- **El SHA-256 de Meta se acepta en hexadecimal o en base64**: los ejemplos
  de Meta traen las dos formas. Sin el dato no hay contra qué comparar y vale el
  que calcula el sistema de tickets al guardar.
- La fila se escribe al final del intento con su estatus (`received`,
  `rejected` o `failed`); M2 la actualiza. `received` aún no le contesta al
  trabajador: eso es M3.

**Verificación humana pendiente (teléfono, 2026-12-09):** mandar una foto y un
PDF al número de pruebas y confirmar en el log o en `media_intakes` el host de
la URL de descarga (para `META_MEDIA_ALLOWED_HOSTS`) y la forma del `sha256`.
Con M2, si todo pasa, el comprobante aparece en la bandeja de Finanzas como
`C-N`. **Ojo:** la prueba va contra el bot al que apunta el webhook de Meta; el
`.env` del bot de desarrollo en esta máquina tiene vacíos los cuatro secretos
de Meta (con B1 no arranca así), así que ahí no sirve.

#### M2 — Subir y crear el borrador 🟡

`services/ticket_system/client.py`: `upload_intake_file(content, filename)` y
`create_intake(...)`, con las formas de §2.3. Aceptar `200` y `201`. Tras cada
paso, actualizar el `status` de `media_intakes`. Un fallo se registra con su
error y se le avisa al trabajador; no hay reintento automático (mismo criterio
que la decisión #21).

**Pruebas.** Con `pytest-httpx`: forma exacta de las dos peticiones (cabecera
del token, cuerpo crudo, JSON). `422` del servidor → `failed` y aviso.

**Hecha el 2026-12-08** (`services/media/submitter.py`, `upload_intake_file` y
`create_intake` en `services/ticket_system/client.py`, pruebas en
`test_intake_submitter.py`). Lo que se decidió al hacerla:

- **El archivo se sube en cuanto se baja**, antes de preguntar nada: así no se
  queda en memoria mientras se espera al trabajador; M3 solo necesitará el
  `sha256` y el nombre para crear el borrador al final.
- **Hasta que exista M3, el borrador se crea en seguida**, sin cliente y como
  `desconocido` (lo que el plan pide cuando nadie contesta), y se confirma
  con su número. Con eso la foto ya llega completa a la bandeja; M3 inserta las
  preguntas antes de crear.
- **Una foto no trae nombre**: se le pone `whatsapp-<sha>.jpg`; un documento
  conserva el suyo (el otro lado lo limpia y le corrige la extensión).
- Sin `external_user_id` no se sube nada: `failed` y el mismo aviso que en
  tickets (decisión #14).
- **Probado contra el cgho-ops de desarrollo** desde el contenedor del bot:
  subir, crear y repetir la creación devuelven el mismo borrador.
- Un intento que se cae entre bajar y crear se queda en `received` o
  `uploaded`: el reproceso de B7 no lo repite (ya está en la bitácora), y con
  el `media_id` se puede reintentar a mano mientras Meta conserve el archivo
  (30 días).

#### M3 — Conversación 🟡

**Cambios.**

1. La sesión gana `kind`: `"ticket"` (la de hoy) o `"intake"`. Una sesión sin
   `kind` es de tickets.
2. Los medios tienen su propio debounce, separado del buffer de texto: varios
   archivos seguidos del mismo trabajador forman **una tanda** (tope de 10). El
   cliente y el tipo se preguntan una vez por tanda; cada archivo es su propio
   borrador.
3. Si al cerrar la tanda hay otra sesión activa, se espera (reintento cada 15 s
   hasta 5 min). Si sigue ocupada, los borradores se crean sin cliente y con
   tipo `desconocido`: no se pierde nada.
4. Mensajes al trabajador:
   - Al recibir: «Recibí 1 comprobante: Transferencia · $12,500.00 ·
     05/11/2026. ¿De qué cliente es? Escribe el nombre.» Sin extracción, solo
     «Recibí 1 comprobante».
   - Cliente: mismo mecanismo que tickets (búsqueda, lista con «Sin cliente»),
     con los títulos recortados de B2.
   - Tipo: tres botones, «Cobro a cliente», «Pago o gasto», «No sé» (los tres
     caben en 20 caracteres).
   - Al terminar: «Enviado a Finanzas para verificación (C-31).» Si el servidor
     marcó `possible_duplicate`, agregar que parece repetido.
5. Vencimientos: cliente → sin cliente; tipo → `desconocido`. En los dos casos
   el borrador se crea.

**Pruebas.** Flujo completo de un archivo; tanda de tres con una sola pregunta;
los dos vencimientos; texto que llega durante la espera de cliente se toma como
la respuesta; sesión de tickets activa al llegar un medio.

**Hecha el 2026-12-08** (`services/media/batch.py`, la conversación en
`services/conversation/orchestrator.py`, pruebas en
`test_intake_conversation.py` y `test_intake_submitter.py`). Lo que se decidió
al hacerla:

- **La pregunta de cliente es la de los tickets**, sin copiarla: después del
  cliente, `_after_client` decide por `kind` si sigue la prioridad o el tipo.
  Las sesiones nuevas de ticket guardan `kind: "ticket"` explícito.
- **La tanda solo guarda lo necesario para crear el borrador** (el archivo ya se
  subió en M2): `sha256`, nombre, pie de foto, lectura y la persona.
- **Lo que pasa del tope de 10 se vuelve otra tanda**, con su propia pregunta.
- **Si un bloque de texto reemplaza una tanda** (la regla de B8), sus borradores
  se crean con el cliente que ya se hubiera escogido y como `desconocido`, en
  vez de registrarse como ticket fallido.
- **Una sola confirmación por tanda** («Enviados a Finanzas para verificación
  (C-31, C-32)»), que cuenta los repetidos y las fallas sin detener a los
  demás.
- El tipo vence con la misma espera que la prioridad
  (`PRIORITY_RESPONSE_TIMEOUT_SECONDS`).

#### M4 — Extracción con Claude Haiku 🟡

**Antes de escribir código**, leer la documentación vigente del SDK de Anthropic
para Python (en Claude Code, la skill `claude-api`). El SDK cambia más rápido
que este plan.

**Cambios.**

1. `api/requirements.txt`: el SDK oficial `anthropic`, con la versión fijada a
   la que se instale. **No** llamar a la API con `httpx` a mano. Ojo: el SDK 1.x
   usa `httpx2` y no `httpx`, así que `pytest-httpx` no intercepta sus
   peticiones; por eso las pruebas usan un extractor falso (punto 5).
2. `services/llm/vision.py`, con el mismo patrón que `services/llm/`:
   - Protocolo `ReceiptExtractor` con
     `async def extract(content: bytes, media_type: str) -> ReceiptExtraction | None`.
     **Nunca lanza.**
   - `AnthropicReceiptExtractor`: cliente `AsyncAnthropic`, modelo
     `claude-haiku-5-5`, salida estructurada con `messages.parse(...)` y un
     modelo Pydantic como `output_format`. La imagen va como bloque `image` en
     base64 y el PDF como bloque `document`, antes del texto. Esfuerzo `low`.
   - Revisar `stop_reason` antes de leer el resultado: si es `refusal`, no hay
     extracción.
   - `NullReceiptExtractor` para `VISION_PROVIDER=none`: devuelve `None`.
   - Los XML no se mandan al modelo: `extraction` va en `null`.
3. `services/llm/receipt.py`: validación después del modelo, sin lanzar. Monto
   con forma `^\d{1,10}\.\d{2}$` y mayor que cero; fecha ISO, no futura. Lo que
   no cumpla va en `null` con un aviso en `warnings`. Textos recortados
   (`concept` 255, `reference` 100).
4. Ajustes en `config.py` y en los dos compose: `VISION_PROVIDER`
   (`none` | `anthropic`, default `none`), `ANTHROPIC_API_KEY`, `VISION_MODEL`
   (default `claude-haiku-5-5`), `VISION_TIMEOUT_SECONDS` (default 30). El
   validador de B1 exige la llave cuando el proveedor es `anthropic`.
5. La instrucción al modelo dice: copia lo que está escrito; si un dato no se
   lee con claridad, `null`; no deduzcas el cliente; el monto es el total de la
   operación, no un saldo ni una comisión.

**Pruebas.** Con un extractor falso inyectado, como hoy se inyecta el de
DeepSeek: resultado bueno, resultado con monto inválido (queda `null` con
aviso), excepción (el borrador se crea sin extracción), rechazo del modelo. Una
prueba `live` aparte, fuera de la corrida normal, con un comprobante de ejemplo
sin datos reales.

**No hacer.** No usar el resultado para elegir cliente ni tipo. No reintentar la
extracción en bucle: un intento.

**Hecha el 2026-12-08, apagada** (`services/llm/vision.py`,
`services/llm/receipt.py`, SDK `anthropic==2.18.0`; pruebas en
`test_receipt_reading.py`, `test_intake_submitter.py`,
`test_intake_conversation.py` y `test_config.py`). Lo que se decidió al hacerla:

- **La lectura corre a la par de la subida** (`asyncio.gather`), no después: el
  trabajador no espera dos veces. Si no hay persona del otro lado
  (`external_user_id`), no se lee: no se paga una lectura que no va a ningún
  lado.
- **La tanda espera a los archivos que se siguen leyendo.** Un contador por
  teléfono en Redis (`bot:pending:media_batch:*`, con TTL de 2 minutos por si el
  proceso muere) pospone el cierre igual que una conversación en curso: sin él,
  una foto que tardara más que la ventana de 15 s abría una segunda pregunta.
- **La forma que se le pide al modelo es plana** (`ReceiptReading`, todo
  obligatorio pero anulable, catálogos como `Literal`) y aquí se arma la
  `extraction` del contrato (`schema_version` 1, `extractor.method = "vision"`).
- **Lo que no se manda:** XML, imágenes de más de 5 MB (el tope de la API) y
  todo si `VISION_PROVIDER=none`.
- **El tiempo:** `VISION_TIMEOUT_SECONDS` (30) cubre todo; el SDK reintenta una
  vez lo que vale la pena (red, 429, 5xx) dentro de ese tiempo.
- **Las pruebas simulan la API con un transporte de `httpx2`** además del
  extractor falso del plan: así se prueba la forma exacta de la petición
  (imagen o documento antes del texto, salida estructurada, esfuerzo `low`).
- **Comprobante de ejemplo** sin datos reales:
  `scripts/sample_receipt.py` (antes en `api/tests/fixtures/`) escribe un PDF; lo usa la prueba `live`
  y sirve para probar con el teléfono (README, «Probar la lectura de
  comprobantes con el teléfono»).

**Verificación humana.** Con la llave en desarrollo y solo con el comprobante de
ejemplo (o capturas inventadas): correr la prueba `live`
(`pytest -m live -k receipt`) y mandar el PDF por WhatsApp; el borrador debe
salir en la bandeja con monto, fecha y referencia sugeridos. Encenderla en
producción espera la llave con facturación y el aviso de privacidad.

#### M5 — Prueba de humo con medios 🟡

1. `scripts/meta_sink.py`: atender `GET /vXX/<media_id>` (devuelve una `url` que
   apunta al propio sink) y servir un archivo de ejemplo. Agregar el host del
   sink a `meta_media_allowed_hosts` solo en ese entorno.
2. `scripts/smoke_test.py`: un caso que manda un mensaje `image` firmado y
   comprueba la fila en `media_intakes` y el borrador del otro lado.
3. **Verificación humana con el teléfono real** (disponible desde el
   2026-11-12). Mandar y anotar el resultado de cada uno:
   - una foto de un ticket de compra;
   - una captura de una transferencia;
   - un PDF de un comprobante bancario;
   - un XML de CFDI;
   - un sticker (debe contestar qué se acepta);
   - un archivo de más de 10 MB;
   - tres fotos seguidas (una sola tanda, una sola pregunta);
   - un comprobante de un cliente de nombre largo (B2).

   Anotar además el host real de las URL de descarga de Meta, para fijar
   `meta_media_allowed_hosts`.

**Partes 1 y 2 hechas el 2026-12-08** (`scripts/meta_sink.py`, fase 3 de
`scripts/smoke_test.py`, la regla de origen en `services/meta/client.py` y su
prueba en `test_meta_media.py`). Lo que se decidió al hacerlas:

- **El host del sink no se agrega a `meta_media_allowed_hosts`**, como decía el
  punto 1: el sink es `http` y la descarga exige `https`. En su lugar, el
  cliente acepta además una URL **del mismo origen que `META_GRAPH_BASE_URL`**
  (esquema, host y puerto): ahí el token ya viaja en cada llamada, así que no se
  le da a nadie nuevo, y en producción ese origen es `https://graph.facebook.com`.
- **El PDF sale de `scripts/sample_receipt.py`**, junto al guion: una sola
  fuente, sin datos reales. Al principio salía de la imagen desplegada
  (`tests/fixtures/`), pero desde B13 la imagen ya no trae `tests/` (la prueba
  de humo de `rc2` lo encontró el 2026-12-17); la fixture de las pruebas ahora
  lo carga de `scripts/`.
- **Cliente «Sin cliente» y tipo «No sé»**, como el ticket de prueba: el
  borrador no se cuelga de un cliente real. Deja un borrador en la bandeja, con
  el marcador en el pie de foto, que Finanzas descarta.
- **`setup` espera a que el bot responda** por el proxy y muestra su log si no;
  con `all`, `teardown` corre aunque `setup` falle.

**No se pudo correr completa en local:** el bot de desarrollo no conectaba a la
base. Se creyó que era la contraseña de `bot_role`; el 2026-12-10 se vio que el
rol y `bot_db` nunca se habían creado en el Postgres de desarrollo de cgho-ops
(Postgres contesta «password authentication failed» también cuando el rol no
existe). Ya se crearon con `ops/create-bot-db.sh`; ahora el bot de desarrollo
se detiene en B1 por los cuatro secretos de Meta vacíos. Es del entorno, no de
esta orden. Se comprobó que `setup`
lo detecta y que `teardown` deja todo como estaba. Correrla cuando el bot de
desarrollo arranque, o en el servidor.

**Parte 3 hecha el 2026-12-17** en la VM de prueba (`rc1`, con la lectura de
Haiku prendida ahí a propósito): PDF, XML de CFDI, foto de ticket, captura de
transferencia, sticker (contesta qué se acepta), archivo de más de 10 MB
(rechazado), tres fotos seguidas (una tanda), duplicados detectados y un cliente
de nombre largo, todo bien. La prueba de humo pasó completa (65/65). De esa
prueba salieron dos cambios: la ventana de la tanda bajó de 15 a 5 s (con dos
comprobantes leídos, la pregunta llega en unos 10 s) y la orden M6.

#### M6 — Pista de cliente 🟡

**Problema (visto con el teléfono el 2026-12-17).** El trabajador manda la foto y
escribe el nombre del cliente antes de que el bot pregunte. Ese texto entraba al
buffer de texto como un mensaje nuevo: la tanda cerraba y preguntaba «¿De qué
cliente es?», nadie contestaba (ya se había contestado), y el texto acababa
siendo un ticket con el nombre del cliente por título.

**Cambio.**

1. **La tanda cuenta como abierta desde que llega el mensaje del archivo**, antes
   de bajarlo: `inbox` sube el contador de pendientes (`media_arriving`) y lo
   baja al terminar, también si el archivo se rechaza o falla (`media_settled`).
   Sigue abierta mientras espera sus 5 s y mientras sale la pregunta (marca
   `bot:closing:media_batch:*`, que pone el vigilante).
2. **Un texto con la tanda abierta y sin otra conversación es pista**, no ticket:
   se guarda en `bot:hint:media_batch:{teléfono}` con su `wamid` y dura lo que la
   tanda. Con otra conversación en curso, el texto es de ella, como siempre.
3. **Al cerrar, se busca el cliente con la pista**: los textos (el más reciente
   primero) y después los pies de foto, hasta tres búsquedas. Con coincidencias,
   la pregunta ya es la lista («Recibí 2 comprobantes. ¿De cuál de estos clientes
   son?», con «Sin cliente»); se confirma siempre (decisión #5). Un texto sin
   coincidencias se dice («No encontré un cliente «…»») y se pregunta normal; un
   pie de foto sin coincidencias no se menciona (puede ser «pago de la luz»). Si
   la búsqueda falla, se pregunta normal.
4. **Nada se pierde:** si el archivo no forma tanda (rechazado, falló la subida),
   las pistas vuelven al buffer con su `wamid` y siguen su camino; si la tanda se
   crea sin preguntar (otra conversación), también; lo que llega mientras sale la
   pregunta entra como respuesta; y al arrancar, las pistas de un teléfono sin
   tanda vuelven al buffer.

**Fuera, a propósito.** El texto mandado **antes** del archivo sigue siendo un
ticket: cubrirlo pide sacar mensajes de un buffer que puede estar cerrando. Un
pendiente sin relación mandado justo después de una foto se toma como pista; como
no encuentra cliente, el bot lo dice y el trabajador lo vuelve a mandar. No se
convierte en ticket para no repetir el ticket vacío con un nombre mal escrito.

**Pruebas.** `tests/test_client_hint.py`: el nombre durante la descarga y con la
tanda esperando saca la lista sin «Escribe el nombre»; sin coincidencias se dice;
la pista más reciente primero; el pie de foto, y el texto le gana; un pie que no
es cliente no dice «No encontré»; sin tanda o con otra conversación el texto
sigue su camino; la búsqueda que falla; el archivo que no entra suelta la pista
con su `wamid`; lo que llega mientras sale la pregunta es la respuesta; y el
arranque devuelve las pistas sin tanda.

**Verificación humana hecha el 2026-12-17** con `v0.1.0-rc2` en la VM: una foto
con el nombre escrito enseguida (sale la lista), una con el nombre en el pie,
un nombre con error de dedo («No encontré…») y una foto sola (pregunta normal),
todo bien. La prueba de humo pasó otra vez completa (65/65), ya con el
comprobante de ejemplo en `scripts/`.
