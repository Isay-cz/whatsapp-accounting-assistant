# WhatsApp Accounting Assistant

Bot que recibe mensajes de clientes reenviados por trabajadores de un despacho contable vía WhatsApp, extrae un título con un LLM, confirma cliente y prioridad, y crea el ticket en **CGHO Sistema de Tickets** (repo hermano, gestión de tickets/clientes/departamentos). Este repo es una capa delgada de captura + extracción — no gestiona tickets ni tiene interfaz propia; ver `CLAUDE.md` para el detalle completo de alcance y decisiones de arquitectura.

---

## Contexto

Los trabajadores reenvían al bot los mensajes que reciben de clientes por WhatsApp. El bot agrupa esos mensajes en bloques (debounce), extrae un título con un LLM, confirma cliente y prioridad por WhatsApp, y crea el ticket vía la API del sistema de tickets. Objetivo estrecho y deliberado: **recibir → agrupar → extraer → confirmar → crear ticket**.

---

## Stack

| Capa | Tecnología |
|---|---|
| Mensajería | WhatsApp Cloud API (Meta) directa — no Twilio |
| Backend | FastAPI (async) + SQLAlchemy 2.x + Alembic |
| Base de datos | PostgreSQL — compartido a nivel de proceso con CGHO Sistema de Tickets, base de datos y rol propios |
| Buffer / sesiones | Redis — compartido a nivel de proceso, namespaced con prefijo `bot:` |
| LLM | DeepSeek (`deepseek-v4-flash`), detrás de una interfaz swappable |
| Deploy | Docker Compose, stack independiente del sistema de tickets |

---

## Arquitectura del sistema

```
WhatsApp (cliente)
      │
      ▼
Trabajador reenvía mensaje
      │
      ▼
Meta Cloud API ──► POST /webhook
                       │
                       ├─ Firma X-Hub-Signature-256
                       ├─ Whitelist (tabla workers)
                       ├─ Guardado raw_message (idempotente por wamid)
                       │
                       ▼
                Buffer en Redis (debounce 30-60s)
                       │
                       ▼
                Extracción de título (DeepSeek, con fallback determinista)
                       │
                       ├─► ¿Cliente? → búsqueda en sistema de tickets → desambiguación
                       ├─► ¿Prioridad? → botones alta/media/baja
                       │
                       ▼
                POST /internal/tickets (sistema de tickets)
                       │
                       └─► Confirmación al trabajador por WhatsApp
```

No hay interfaz de gestión ni dashboard en este repo — viven en el sistema de tickets.

---

## Modelo de datos

Tres tablas únicamente. `Client`, `Department` y `Ticket` se eliminaron del modelo local (esos datos viven en el sistema de tickets).

```
workers ──► raw_messages ──► ticket_creations
   └──────────────────────────────┘
```

- `workers`: whitelist de trabajadores. Se mantiene sola: un task en segundo plano hace poll de `GET /internal/workers` del sistema de tickets cada `WORKER_SYNC_INTERVAL_SECONDS` y reconcilia la tabla completa (ver CLAUDE.md, decisión #15). `external_user_id` es una referencia externa (el UUID de `users` del sistema de tickets, sin FK real) que se manda como `created_by` al crear un ticket. `phone_number` se guarda normalizado a solo dígitos (decisión #18).
- `raw_messages`: payload crudo del webhook, idempotente por `wamid`. `ticket_creation_id` apunta al intento de creación que generó ese bloque de mensajes (N mensajes → 1 intento).
- `ticket_creations`: (también con FK a `workers`) bitácora de lo que el bot mandó crear — título, entidades, prioridad, cliente — más lo que devolvió el sistema de tickets (`ticket_number` y UUID). Registra también los intentos fallidos, con el error. Es auditoría del momento en que se creó, **no** un espejo del ticket: si allá lo renombran, esta tabla no se entera (ver CLAUDE.md, decisión #20).

---

## Estructura del repositorio

```
api/
├── routes/webhook.py          # dispatcher Cloud API — GET (verify) + POST /webhook
├── models/                    # orm.py (Worker, RawMessage, TicketCreation), schemas.py
├── services/
│   ├── meta/                   # cliente Graph API: texto, listas, botones
│   ├── llm/                    # extracción — interfaz única, proveedor intercambiable
│   │                           # entities.py: regla verbatim de entidades
│   ├── buffer/                 # debounce genérico sobre Redis
│   ├── conversation/           # orquesta cliente/prioridad/creación de ticket
│   │                           # description.py: entidades + mensajes crudos
│   ├── ticket_system/          # cliente HTTP hacia la API del sistema de tickets
│   └── alerts/                 # notificador de eventos de alerta de Meta
├── core/security.py            # firma X-Hub-Signature-256 + token interno saliente
└── tests/                      # pytest — ver sección Pruebas
db/migrations/                  # Alembic
scripts/                        # prueba de humo del despliegue — ver scripts/README.md
├── smoke_test.py               # webhook público + flujo completo contra la VM
└── meta_sink.py                # recibe la salida del bot en vez de mandarla a Meta
docker-compose.yml              # solo `api`, se une a la red externa `cgho_net`
docker-compose.test.yml         # postgres/redis desechables, solo para pytest
docs/
├── whatsapp-webhook-reference.md
└── bot-diseno-flujo-cliente.md
CLAUDE.md
```

---

## Setup local

### Prerrequisitos
- Docker y Docker Compose
- Python 3.12+
- Cuenta de Meta Business Manager con número de WhatsApp Cloud API configurado
- El stack de CGHO Sistema de Tickets levantado: es el dueño de la red Docker `cgho_net` y la crea al arrancar, además de proveer Postgres y Redis. Si no está arriba, `docker compose up` de este repo falla con `network cgho_net not found`.
- La base `bot_db` y el rol `bot_role` creados en ese Postgres con `ops/create-bot-db.sh` del repo del sistema de tickets. Hay que volver a correrlo si se recrea el volumen de Postgres de ese stack

### 1. Variables de entorno

```bash
cp .env.example .env
# Editar .env con las credenciales reales (Meta, DeepSeek, INTERNAL_API_TOKEN)
```

### 2. Levantar el servicio

```bash
docker compose up
```

Las migraciones corren solas al arrancar el contenedor (`api/entrypoint.sh` ejecuta `alembic upgrade head`); no hay que lanzarlas a mano.

### 3. Dar de alta a un trabajador

No se captura aquí. La whitelist se sincroniza sola desde el sistema de tickets (CLAUDE.md, decisión #15): en su pantalla de Usuarios, ponerle a la persona su número de WhatsApp y prender la columna **Bot**. El bot lo ve en su siguiente ciclo de poll (`WORKER_SYNC_INTERVAL_SECONDS`, 5 minutos por default). Una fila insertada a mano en `workers` se desactiva en ese mismo ciclo, porque no aparece en el roster.

### 4. Registrar el webhook en Meta

En Meta for Developers → tu app → WhatsApp → Configuration, apunta el webhook a `https://<dominio>/bot/webhook` con el `META_VERIFY_TOKEN` configurado en `.env`. El prefijo `/bot` lo pone el Caddy del stack de cgho-ops, que es por donde entra el webhook hoy (CLAUDE.md, decisión #17).

---

## Pruebas

Requieren un Postgres y un Redis desechables (no el stack compartido de producción):

```bash
docker compose -f docker-compose.test.yml up -d
pip install -r api/requirements-dev.txt
export DATABASE_URL=postgresql://bot_test:bot_test@localhost:55432/bot_test
export REDIS_URL=redis://localhost:56379/1
alembic upgrade head        # desde la raíz del repo: ahí vive alembic.ini
cd api && pytest
```

Hace falta Python 3.11 o más nuevo; el CI y la imagen usan 3.12. Si el del equipo es anterior, con los dos servicios de arriba levantados, desde la raíz del repo:

```bash
docker run --rm --network host -v "$PWD:/repo:ro" python:3.12-slim sh -c '
  cp -r /repo /tmp/r && cd /tmp/r && pip install -q -r api/requirements-dev.txt
  export DATABASE_URL=postgresql://bot_test:bot_test@localhost:55432/bot_test
  export REDIS_URL=redis://localhost:56379/1
  alembic upgrade head && cd api && pytest -q'
```

`tests/test_ticket_lifecycle.py` recorre el ciclo de vida completo de un ticket sin estar conectado a Meta: entra por el webhook firmado y sale en `POST /internal/tickets`, con el buffer, las sesiones y el flujo conversacional reales. Solo se interceptan las respuestas de red (Meta, DeepSeek, sistema de tickets), así que también verifica la forma de los requests salientes. Cubre mensaje único, varios mensajes agrupados por el refresh del debounce, reintento de Meta con el mismo `wamid`, fallo del LLM, "Sin cliente" y los dos timeouts.

En la corrida normal, los clientes de `services/meta`, `services/ticket_system` y `services/llm` se prueban con mocks — nunca contra Graph API, el sistema de tickets real o DeepSeek; salir de verdad es exclusivo de las pruebas `live` de abajo. `services/buffer` se prueba contra Redis real (necesita TTL real, no tiene sentido simularlo).

`tests/test_internal_contract.py` compara lo que el bot manda y lee con `tests/contract/internal-openapi.json`, una copia idéntica de la foto del contrato `/internal` que vive en cgho-ops (`backend/tests/contract/`). No se edita aquí: cuando el contrato cambia allá, se copia otra vez **a mano** y se corre esta suite. Con la copia vieja, las pruebas siguen en verde.

### Pruebas en vivo (servicios reales)

`tests/test_ticket_lifecycle.py` no sale a la red: todas las respuestas están simuladas, así que no detecta si DeepSeek cambió de formato o si el sistema de tickets cambió su contrato. Para eso está `tests/test_live_integration.py`, marcado `live` y **excluido de la corrida normal** (`addopts = -m "not live"` en `pytest.ini`). Se pide a propósito, desde un contenedor efímero del stack normal — así resuelve `postgres`, `redis` y `tickets-api` en `cgho_net`, toma el `.env` actual y **no reinicia el bot que ya está corriendo**:

```bash
docker compose run --rm --no-deps api \
    sh -lc "pip install -q -r requirements-dev.txt && pytest -m live -s"
```

Qué es real ahí: DeepSeek (verifica que el prompt siga devolviendo `{"title": "...", "entities": {...}}` — si degradara a fallback, un mock nunca lo notaría), el sistema de tickets (**crea un ticket de verdad**) y la base del bot (escribe en `raw_messages` y `ticket_creations` con commit; esas filas se quedan, con `wamid` `wamid.live-test.*`). Meta siempre queda mockeado: no hay número de Cloud API verificado todavía, y además el `phone_number_id` se sobrescribe con un valor falso para que sea imposible mandar un WhatsApp desde una prueba. El ticket se crea con prioridad baja y sin cliente a propósito — un ticket de prueba no debe encabezar la cola de nadie ni colgarse del historial de un cliente real.

La lectura de comprobantes (orden M4) tiene su propia prueba `live` en `tests/test_receipt_reading.py`: manda a Anthropic un PDF **inventado** (`scripts/sample_receipt.py`) y comprueba monto, fecha y cuenta. Solo corre si `ANTHROPIC_API_KEY` está en el entorno; sin ella se salta.

### Probar la lectura de comprobantes con el teléfono

La lectura viene apagada (`VISION_PROVIDER=none`). Para verla funcionar en desarrollo, **solo con comprobantes inventados**:

1. En el `.env`: `VISION_PROVIDER=anthropic` y `ANTHROPIC_API_KEY=<la llave>`. Con `anthropic` y sin llave el bot no arranca.
2. `docker compose up -d api` (recrea el contenedor con las variables nuevas).
3. Generar el comprobante de ejemplo, `python scripts/sample_receipt.py comprobante-ejemplo.pdf`, y mandarlo por WhatsApp (o una captura de pantalla de él).
4. En la bandeja de cgho-ops (`/finanzas/bandeja`), el borrador sale con monto, fecha y referencia sugeridos; en `media_intakes.extraction` queda lo mismo.

Al terminar, regresar a `VISION_PROVIDER=none`. Encenderla con comprobantes reales pide antes el aviso de privacidad (plan de cgho-ops, §2.7): la foto sale a Anthropic.

### Prueba de humo del despliegue

Las dos corridas anteriores entran por ASGI, dentro del proceso: ninguna prueba el camino de red que usaría Meta. Para eso está `scripts/smoke_test.py`, que corre **en el servidor** y entra por HTTPS público → reverse proxy → contenedor desplegado:

```bash
scp scripts/*.py <usuario>@<vm>:~/whatsapp-accounting-assistant/scripts/
ssh <usuario>@<vm> 'cd ~/whatsapp-accounting-assistant/scripts && python3 smoke_test.py all'
```

Es la única capa que detecta un alias de red equivocado, una ruta de proxy faltante o un `META_APP_SECRET` que no es el que Meta usa para firmar — cosas invisibles para pytest que rompen el bot en producción. La salida hacia Meta la recibe `scripts/meta_sink.py` (contenedor local), así que el flujo completo corre de verdad sin número de Cloud API verificado. Detalle en `scripts/README.md`.

---

## Desplegar

Un push a `main` **no despliega**: el CI corre las pruebas y publica las imágenes `:main` y `:<sha>`, que nadie usa en el servidor. Lo que despliega es un tag de release:

```bash
git tag v0.1.0
git push origin v0.1.0
```

El CI corre las pruebas; si pasan, publica `:0.1.0` y mueve `:latest`. El WUD del stack de cgho-ops vigila también este contenedor y revisa GHCR una vez por noche, a las 03:00 (CDMX): ve el nuevo `:latest` y recrea el bot. Las migraciones corren solas al arrancar (`api/entrypoint.sh`).

- Para aplicar una versión **ya**: `docker compose -f docker-compose.prod.yml pull && docker compose -f docker-compose.prod.yml up -d`.
- Un tag con guion (`v0.1.0-rc1`) publica su versión pero **no** mueve `:latest`: sirve para probar una imagen en la VM fijando ese tag.
- WUD no aplica cambios al compose ni al `.env` (una variable nueva, el healthcheck): esos se copian al servidor y llevan `up -d` a mano.
- El contenedor **no arranca** si falta alguna variable obligatoria (`META_*`, `INTERNAL_API_TOKEN`, `TICKET_SYSTEM_BASE_URL`): antes de desplegar, revisar el `.env` del servidor contra `.env.example`.

### Volver a la versión anterior

1. En `docker-compose.prod.yml` del servidor, fijar el tag anterior (`image: ghcr.io/isay-cz/whatsapp-accounting-assistant:0.1.0`) **y cambiar la etiqueta a `wud.watch=false`**; si no, WUD lo vuelve a subir en la siguiente revisión.
2. `docker compose -f docker-compose.prod.yml up -d`.
3. Arreglar en `main`, publicar un tag nuevo y regresar el compose a `:latest` con `wud.watch=true`.

Volver atrás la imagen no revierte el esquema: si la versión mala migró `bot_db`, el camino es un arreglo hacia adelante.

---

## Variables de entorno

Ver `.env.example` para la lista completa. Se inyectan por Docker Compose (`environment:`) — nunca `env_file` dentro de `Settings` de pydantic ni `load_dotenv()` en otro lado.

| Variable | Descripción |
|---|---|
| `DATABASE_URL` | Conexión a Postgres (base y rol propios del bot) |
| `REDIS_URL` | Conexión a Redis compartido (namespaced `bot:`) |
| `DEEPSEEK_API_KEY` / `DEEPSEEK_MODEL` | Extracción de título |
| `META_APP_SECRET` / `META_VERIFY_TOKEN` / `META_ACCESS_TOKEN` / `META_PHONE_NUMBER_ID` | WhatsApp Cloud API |
| `META_GRAPH_BASE_URL` | Solo pruebas de despliegue: apunta la salida a `scripts/meta_sink.py` en vez de a Meta. En producción se deja sin definir (default `https://graph.facebook.com`) |
| `INTERNAL_API_TOKEN` | Token compartido con el sistema de tickets — solo saliente |
| `TICKET_SYSTEM_BASE_URL` | Base URL de la API del sistema de tickets. Es `http://tickets-api:8000`, **no** `http://api:8000`: este stack también nombra `api` a su propio servicio y ese nombre resuelve al contenedor local |
| `WORKER_SYNC_INTERVAL_SECONDS` | Cada cuánto se refresca la whitelist (default 300) |
| `ALERTS_HEALTHCHECK_URL` | URL de ping de un check de healthchecks.io propio, para las alertas de Meta (cuenta restringida, límite del número a la baja, seguridad). Vacía, solo se escriben en el log. Ver CLAUDE.md, decisión #22 |

---

## Fases

Ver `CLAUDE.md` para el detalle de fases (0–4), decisiones de arquitectura y pendientes que bloquean piezas específicas.

---

*Ver `CLAUDE.md` para contexto completo, decisiones ya tomadas y qué no reabrir sin discusión explícita.*
