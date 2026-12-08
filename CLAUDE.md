# CLAUDE.md — Bot de WhatsApp (CGHO Contadores)

Bot que recibe mensajes de clientes reenviados por trabajadores del despacho vía WhatsApp, extrae un título con un LLM, confirma cliente y prioridad, y crea el ticket en **CGHO Sistema de Tickets** — el sistema interno de gestión (repo separado). Este bot **no gestiona tickets, clientes ni departamentos**: esos datos y esa lógica viven exclusivamente en el sistema de tickets. Este repo es una capa delgada de captura + extracción que termina en una llamada a la API de ese sistema.

**Repo hermano:** `CGHO Sistema de Tickets`. Consultar su `CLAUDE.md` y `DB-SCHEMA.md` para todo lo relacionado a `tickets`, `clients`, `departments`, `users`, `priority`. No se duplica esa información aquí — si algo de esto cambia del otro lado, este archivo se actualiza para reflejarlo, no se asume.

## Plan vigente

`docs/PLAN-AUDITORIA-2026-11.md`: las órdenes de trabajo que salieron de la auditoría de noviembre de 2026 — endurecimiento (`B1`–`B13`) y recepción de comprobantes por WhatsApp para Finanzas (`M1`–`M5`). **Una orden por sesión**; su §0 dice cómo trabajar cada una. El contrato de lo nuevo en `/internal` manda desde `cgho-ops/docs/PLAN-AUDITORIA-2026-11.md` §2.4.

## Qué hace y qué no hace

**Hace:** recibe webhooks de WhatsApp Cloud API, valida whitelist de trabajadores, agrupa mensajes en bloques (buffer/debounce), extrae un título vía LLM, pregunta cliente y prioridad por WhatsApp, crea el ticket vía API del sistema de tickets, confirma al trabajador.

**No hace** (vive en el sistema de tickets): gestión de tickets, dashboard ejecutivo, base de clientes, historial entre departamentos. La interfaz de gestión HTMX y el dashboard Plotly Dash del plan original de este bot **se eliminaron** — quedaron redundantes con las vistas Operación/Dirección del sistema de tickets.

## Stack

- **Backend:** FastAPI (async) + SQLAlchemy 2.x + Alembic
- **DB:** PostgreSQL — **mismo servidor/proceso** que el sistema de tickets, **base de datos separada** (`bot_db`) con rol propio de mínimo privilegio, sin permisos sobre las tablas del otro sistema.
- **Cache/buffer:** Redis — mismo proceso que el sistema de tickets, namespaced por prefijo de llave (`bot:*`). Usado para el buffer de mensajes (debounce 30-60s) y los timeouts de confirmación (cliente, prioridad) — mismo mecanismo de TTL para ambos casos.
- **Mensajería:** WhatsApp Cloud API directa (Meta), **no Twilio** — decisión explícita para evitar el cargo adicional de Twilio, asumiendo el trabajo extra de configuración propia.
- **LLM:** DeepSeek, modelo `deepseek-v4-flash` (el alias `deepseek-chat` se retiró el 24 de julio de 2026 — no usar ese nombre). Posible migración a otro proveedor después; la extracción debe quedar detrás de una sola interfaz/módulo para que cambiar de proveedor no toque el resto del código.
- **Desplegar es empujar un tag `v*` sin guion:** el CI corre las pruebas y solo entonces mueve `:latest`, que el WUD de cgho-ops aplica a las 03:00. Un push a `main` publica `:main` y `:<sha>` y no llega al servidor (README, «Desplegar»). La imagen arranca `uvicorn` sin `--reload` y con **un solo proceso**: los vigilantes del buffer y el poll de la whitelist viven en memoria, así que nunca `--workers`.
- **Deploy:** Docker Compose, **stack independiente** del sistema de tickets — ciclo de deploy propio, porque el bot itera más seguido (prompts, proveedor LLM) y no debe requerir tocar el stack de producción del sistema de tickets. Se conecta a Postgres/Redis compartidos vía red Docker externa (`cgho_net`); **no define esos servicios en su propio `docker-compose.yml`.**
- **Exposición pública:** `api` no publica ningún puerto al host. **Hoy el webhook entra por el Caddy del stack de cgho-ops** (`/bot/*` → `bot-api:8000`; el webhook queda en `/bot/webhook`), que ya administra el certificado. Cloudflare Tunnel fue el plan original y **sigue sin decidirse** (decisión #17): en este repo no existe ningún servicio `cloudflared` ni su configuración.

## Convenciones

- **Idioma:** código, tablas, columnas, endpoints y comentarios en inglés. Mensajes al trabajador (WhatsApp) en español.
- **PKs:** UUID en toda tabla.
- **Timestamps:** `created_at` en toda tabla.
- **Migraciones:** todo cambio de esquema pasa por Alembic.
- **El arranque falla sin secretos:** `Settings` (`api/config.py`) rechaza `META_APP_SECRET`, `META_VERIFY_TOKEN`, `META_ACCESS_TOKEN`, `META_PHONE_NUMBER_ID`, `INTERNAL_API_TOKEN` y `TICKET_SYSTEM_BASE_URL` vacíos o con un valor de relleno. Una variable obligatoria nueva se agrega a `REQUIRED_SETTINGS`. Migrar solo necesita `DATABASE_URL`: `db/migrations/env.py` no importa `config`.
- **Config:** variables de entorno inyectadas directo por Docker Compose (`environment:` en `docker-compose.yml`) — **nunca** `env_file` dentro de `Settings` de pydantic. El `.env` vive solo en el host, para alimentar la interpolación `${VAR}` de `docker-compose.yml`; no se copia ni se monta dentro del contenedor (ver decisión #12).
- **Plan antes de código** en toda feature no trivial.
- **Parsing siempre defensivo** en el webhook (`.get()`, nunca acceso directo por llave/índice) — hay campos de payloads reales de Meta que no están en la documentación oficial.

## Decisiones de arquitectura ya tomadas (no reabrir sin discusión explícita)

1. **Nunca acceso directo a las tablas del sistema de tickets, ni viceversa.** Toda comunicación es vía API HTTP interna, autenticada con un token compartido (`INTERNAL_API_TOKEN`, variable de entorno en ambos stacks, nunca en código ni en docs). Aunque Postgres corre en el mismo proceso físico, cada sistema tiene su propio rol de base de datos sin permisos sobre las tablas del otro. El uso de `INTERNAL_API_TOKEN` es **solo saliente**: este bot lo manda como `Authorization: Bearer` al llamar a la API del sistema de tickets; no expone ningún endpoint que el sistema de tickets necesite invocar de vuelta (ver decisión #15 — es la razón por la que la sync de whitelist es *pull*, no *push*).
2. **`tickets`, `clients`, `departments` no se modelan en este repo.** Se eliminaron los modelos `Ticket`/`Client`/`Department` heredados de la primera versión (Twilio) — esos datos viven solo en el sistema de tickets.
3. **Postgres y Redis compartidos a nivel de proceso, no de datos.** Un solo servidor de cada uno corriendo en la VPS (ahorra recursos en el CX32 de 8GB), pero bases de datos/namespaces separados — nunca queries cruzados entre los dos sistemas.
4. **Cloud API de Meta, no Twilio.** Requiere cuenta de Meta Business Manager verificada, lo cual depende de tener un sitio web activo — engancha con la resolución del dominio `cghocontadores.mx`.
5. **El nombre del cliente nunca se extrae vía LLM.** Siempre se pregunta explícitamente al trabajador después de cerrada la ventana del buffer (no antes, no mezclado con la extracción del título) — la respuesta de texto libre se manda tal cual al endpoint de búsqueda de clientes del sistema de tickets, que regresa máximo 9 coincidencias. El bot arma la lista interactiva con esas coincidencias más una opción fija **"Sin cliente"** (10 elementos en total, el máximo de WhatsApp); siempre lista y nunca botones, con el nombre recortado a los 24 caracteres del título de una fila y completo en la descripción cuando no cupo — así el trabajador no depende del timeout cuando ya sabe que es trabajo interno o no hay cliente claro. Si aun así no contesta antes del timeout, el ticket se crea igual con `client_id = null`. Nunca se asigna un cliente adivinado — una asignación automática silenciosamente equivocada es peor que un ticket temporalmente sin cliente.
6. **El LLM se llama siempre, una vez por bloque de buffer.** No hay un filtro previo que decida si "vale la pena" llamarlo. El volumen y costo (estimado en menos de US$1/mes con `deepseek-v4-flash` al volumen del despacho) no justifican la complejidad de mantener un clasificador propio, y un filtro mal calibrado tiene más riesgo de error silencioso que llamar siempre al LLM.
7. **Fallback determinista si el LLM falla.** Si la llamada de extracción falla o tarda, el título cae a los primeros ~60 caracteres del mensaje crudo. La descripción (mensajes crudos concatenados, con el resumen de entidades antepuesto cuando lo hay — decisión #19) no depende del LLM para existir. La creación del ticket nunca queda bloqueada por una falla del LLM — la función de extracción nunca lanza excepción hacia arriba, degrada internamente.
8. **`department_id` del ticket = departamento del trabajador que reenvía — pero el bot nunca lo maneja.** Se deriva enteramente server-side en el sistema de tickets a partir de `created_by`. El bot no manda `department_id`, no lo guarda localmente, no hace ninguna llamada de seguimiento para asociarlo — es responsabilidad exclusiva del otro sistema. Si queda mal asignado, se corrige después con el mecanismo de traspaso entre departamentos que ya existe ahí.
9. **`priority` siempre se confirma por botones (alta/media/baja) con timeout de 1 minuto.** Si no contesta, se manda "media" por default — nunca se deja sin valor, porque la columna es `NOT NULL` del otro lado.
10. **Deduplicación por `wamid`.** Meta reintenta entregas fallidas hasta 7 días con frecuencia decreciente — todo mensaje se verifica contra `raw_messages` antes de procesar. **Desde la orden B7 (2026-12-08) es un solo `INSERT … ON CONFLICT (wamid) DO NOTHING RETURNING id`:** con `SELECT` y luego `INSERT`, dos entregas simultáneas del mismo mensaje terminaban en 500. Y como la fila se escribe antes de procesar, **`raw_messages.processed_at` se llena solo al terminar** (`services/inbox.py`): al arrancar, después de recuperar los vigilantes, se reprocesan en orden de llegada las filas de la última hora que se quedaron sin él (las más viejas solo se cuentan en el log), y el bloque del buffer quita los `wamid` repetidos al cerrar.
11. **Responder 200 rápido, siempre.** El handler del webhook nunca hace trabajo pesado de forma síncrona (extracción LLM, llamadas al sistema de tickets) — se delega a background task.
12. **Config de un solo mecanismo.** La versión anterior (Twilio) tenía tres formas distintas de cargar `.env` que no se comunicaban entre sí (interpolación de Compose, `env_file` de pydantic inalcanzable dentro del contenedor, y un parche manual en `alembic/env.py`) — de ahí que hoy sea una sola fuente de verdad, sin excepciones.
13. **Sin interfaz de gestión de tickets ni dashboard ejecutivo en este repo.** Quedaron redundantes con las vistas Operación/Dirección del sistema de tickets y se eliminaron del roadmap original.
14. **`created_by` sale de `Worker.external_user_id`.** `Worker` guarda `external_user_id` (el `users.id` del sistema de tickets correspondiente al trabajador), que se manda como `created_by` al crear el ticket. Es una columna UUID nullable **sin FK real** — referencia una fila que vive en la base del otro sistema. Ya **no** se captura a mano: la llena el poll de la whitelist (decisión #15) a partir de `user_id` del roster. Si un `Worker` llega sin `external_user_id`, el flujo aborta la creación y le pide al trabajador que avise a un administrador — nunca se inventa un actor.
15. **La sincronización de la whitelist es *pull*, no *push*.** El bot hace poll periódico (intervalo configurable, default ~5 min) contra `GET /internal/workers` en el sistema de tickets, y hace upsert local sobre `workers` con lo que regresa — nunca al revés. Es consecuencia directa de la decisión #1: el bot no expone ningún endpoint entrante más allá del webhook de Meta. La ventana de hasta un intervalo de retraso es aceptable dado el volumen (~22 personas, altas/bajas poco frecuentes). El poll es autocurativo por diseño — si se pierde un ciclo, el siguiente lo corrige, sin necesidad de reintentos ni botón de resync manual del otro lado. **Implementado** en `services/ticket_system/sync.py`, arrancado como task del `lifespan` en `main.py`; intervalo en `WORKER_SYNC_INTERVAL_SECONDS` (default 300s). Cada ciclo reconcilia la tabla completa: da de alta a los nuevos, recalcula `is_active` como `bot_enabled AND is_active`, y desactiva a los que ya no aparecen en el roster (a alguien le borraron el número del otro lado). Se desactivan en vez de borrarse porque `raw_messages` los referencia por FK. El loop nunca muere por un error: una caída de red se loguea y el siguiente ciclo reintenta.
16. **La confirmación al trabajador usa `ticket_number` (entero secuencial), no el `id` UUID.** El sistema de tickets lo regresa en la respuesta de `POST /internal/tickets` específicamente para esto — un UUID es incómodo de leer o repetir por WhatsApp.
17. **El webhook nunca se expone publicando un puerto del bot en el host.** No hay `ports:` en ningún compose de este repo. **Cómo entra hoy:** por el Caddy del stack de cgho-ops, que reenvía `/bot/*` hacia `bot-api:8000` y aprovecha el certificado que ya administra (la orden O1 del plan de cgho-ops lo limita a `/bot/webhook` y `/bot/health`). `bot-api` es el alias del bot en `cgho_net`, espejo de `tickets-api`: los dos composes nombran `api` a su servicio, así que el nombre pelado resuelve a cualquiera de los dos contenedores. **En revisión (2026-11-12): Cloudflare Tunnel.** El plan original era un contenedor `cloudflared` con su `cloudflared/config.yml` versionado, apuntando solo hacia `api`; **nunca se implementó** (solo se usó un *quick tunnel* en las primeras pruebas) y el dueño no ha decidido si se va a usar. Una vez limitada la ruta de Caddy al webhook (O1) y con la firma de Meta obligatoria (B1), el túnel no reduce lo que queda expuesto: Meta tiene que alcanzar el webhook de cualquier forma. Vale la pena solo en dos casos: si el servidor de producción queda en la oficina sin IP pública ni puertos abiertos, o si se quiere que el sistema de tickets no sea alcanzable desde internet y solo el webhook salga. Se decide con el diagnóstico del servidor de producción; si se adopta, requiere un hostname con DNS en Cloudflare.
18. **Los teléfonos se guardan y se comparan normalizados a dígitos.** El sistema de tickets guarda E.164 con `+` y Meta manda el número sin él, así que `workers.phone_number` guarda solo dígitos y el sync normaliza al hacer el upsert. Además, la búsqueda de whitelist compara **los últimos 10 dígitos** y no la cadena completa: los celulares mexicanos llegan como `52XXXXXXXXXX` o `521XXXXXXXXXX` según el contexto, y comparar todo produciría falsos negativos con los que el bot ignoraría a un trabajador legítimo. Vale para un despacho 100% mexicano; **confirmar contra números reales** cuando el número de Cloud API esté verificado en producción. Ver `services/ticket_system/sync.py`.

19. **Las entidades que extrae el LLM se copian, no se infieren.** Además del título, la misma llamada devuelve `monto`, `fecha`, `rfc`, `periodo` y `tramite`, que se anteponen a la descripción como un bloque separado — el texto del cliente va íntegro y sin tocar debajo. El seguro es la **regla verbatim**: los cuatro primeros solo sobreviven si la cadena aparece literalmente en el bloque de mensajes (`services/llm/entities.py`); lo que no, se descarta con un log. La razón no es el costo (son ~100 tokens más sobre una llamada que ya ocurre siempre): la descripción se escribe **una sola vez** en un sistema que este bot no puede corregir después, así que un RFC alucinado se ve autoritativo y alguien lo copia a un trámite real. `tramite` es el único campo inferido y por eso su defensa es distinta: lista cerrada (`Tramite` en `models/schemas.py`), y lo que no caiga exacto se descarta. **No hay campo de cliente ni de prioridad** — eso lo sigue confirmando el trabajador (decisiones #5 y #9). La degradación es parcial a propósito: si el `title` viene bien pero las entidades vienen malformadas, se pierden las entidades y el título sobrevive.
20. **`ticket_creations` es una bitácora de salida, no un espejo del ticket.** Registra lo que este bot *mandó crear* (título, entidades, prioridad, cliente) más lo que devolvió el sistema de tickets (`ticket_number` y UUID), y **también los intentos fallidos** (`status='failed'` con el error) — que de otro modo no dejan rastro en ningún lado. Si allá renombran o reasignan el ticket, esta tabla no se entera: es auditoría del momento T, no caché, y por eso no contradice la decisión #2. No guarda la descripción: se reconstruye desde los `raw_messages` vinculados más `title` y `entities`, que es lo único de ella que no sale del texto crudo. El vínculo es una FK real local (`raw_messages.ticket_creation_id`, N mensajes → 1 intento), lo que obligó a que el buffer guarde `{wamid, body}` en vez de solo el texto — sin eso no hay forma de saber qué filas compusieron el bloque. `raw_messages.external_ticket_id` se retiró en la misma migración: nadie la escribía y el ticket ahora se alcanza por el join. El parseo del buffer es defensivo para la ventana de transición (bloques ya en Redis con el formato viejo). La bitácora nunca puede tumbar el flujo: si el ticket ya se creó, un error al registrarlo se loguea y se sigue — perder la bitácora es malo, crear el ticket dos veces es peor.
21. **La sesión no se borra hasta que el ticket existe.** Antes se limpiaba al entrar a la creación, así que un `POST /internal/tickets` fallido perdía el bloque de mensajes **y** dejaba al trabajador sin ninguna respuesta: no sabía si su ticket existía. Ahora la limpieza ocurre solo después de la confirmación; si falla, se registra en `ticket_creations`, se le avisa al trabajador y se le vuelven a mandar los botones de prioridad, de modo que un toque reintenta con el bloque intacto. No hay reintento automático: cada intento requiere una persona, así que un sistema de tickets caído no genera una tormenta de requests. La única excepción es el trabajador sin `external_user_id` (decisión #14), donde sí se cierra la sesión — reintentar no arreglaría nada hasta que cambie el roster del otro lado. **Desde la orden B8 (2026-12-08):** tras el fallo la sesión pasa al paso `awaiting_retry`, con su propia ventana (`CREATION_RETRY_WINDOW_SECONDS`, 15 min) y su vigilante; un segundo fallo abre otra ventana y el vigilante que ya corría la respeta (los vigilantes de sesión, al despertar, siguen esperando si la sesión se renovó en el mismo paso). Al vencer **no se reintenta**: se le avisa al trabajador que avise a un administrador y se cierra la sesión (el intento ya está en `ticket_creations`). Antes la sesión solo se renovaba 90 s sin vigilante y el bloque se perdía en silencio. **Una sesión no se pisa:** si un bloque nuevo cierra mientras el trabajador tiene una sesión en curso, el buffer pospone el cierre 15 s, hasta ocho veces; si la sesión sigue ahí, el bloque nuevo la reemplaza, la anterior queda en `ticket_creations` como `failed` con «sesión reemplazada» (salvo que ya estuviera en reintento: su fallo ya está registrado) y se le avisa al trabajador.
22. **Las alertas de Meta van a un check de healthchecks.io.** Decidido por el dueño el 2026-11-12. Meta manda al mismo webhook avisos sobre la cuenta (`account_update`), el límite de mensajes del número (`phone_number_quality_update`, solo cuando baja) y seguridad (`security`); si restringe el número, el bot deja de funcionar y antes nadie se enteraba hasta notar que no contestaba. Ahora `services/alerts/` manda un `POST` a `<ALERTS_HEALTHCHECK_URL>/fail` con el aviso en el cuerpo, y healthchecks.io notifica por los canales que ya tenga. Es el servicio que el sistema de tickets ya usa para sus latidos (su decisión #43): no agrega proveedor, cuenta ni dependencia, y **no puede ser WhatsApp**, porque lo que se avisa es que WhatsApp falló. Es un check **propio**, distinto del latido con el que cgho-ops vigila el `/health` de este bot: mezclarlos haría que una alerta de Meta se viera igual que un bot caído. Sin la variable, las alertas solo van al log. `notify` nunca lanza y sale en segundo plano: el webhook contesta 200 igual (decisión #11). **Consecuencia operativa:** healthchecks.io avisa solo en el paso de verde a rojo, así que después de atender una alerta hay que regresar el check a verde a mano; mientras siga en rojo, una segunda alerta queda en su registro pero no notifica.
23. **Un bloque de mensajes crea un solo ticket: llave de idempotencia y candado.** Decidido el 2026-11-12 en la auditoría y ejecutado el 2026-11-24 (orden B5; su pareja es la O3 de cgho-ops, su decisión #70). Antes, un doble toque al botón de prioridad, el toque que coincidía con el vencimiento de la prioridad, o un `POST /internal/tickets` que tardaba más de 10 s mientras el sistema de tickets sí creaba el ticket, terminaban en dos tickets (en el último caso se registraba «falló» y el reintento creaba otro). Ahora: **cada bloque lleva un `attempt_id`** (UUID, en la sesión desde `on_buffer_close`) que viaja como cabecera `Idempotency-Key` y se repite en cada reintento de ese bloque; el sistema de tickets responde `201` la primera vez y `200` con el mismo ticket después, y **los dos son éxito**. Una sesión escrita por una versión anterior no trae la llave: `_finish` la genera y la guarda antes de llamar. **`_finish` toma un candado** (`bot:locks:finish:{phone}`, `SET NX EX 30`, se suelta en `finally`) y, **ya con él, vuelve a leer la sesión**: si ya no existe, cambió de paso o es de otro bloque (`attempt_id` distinto), sale sin hacer nada. Sin la relectura, el toque que toma el candado justo cuando el primero lo suelta trae el estado de antes y repetiría la confirmación y la bitácora. La idempotencia de verdad vive del otro lado, en su base; el candado solo ahorra la llamada y el mensaje repetido. Contrato aditivo: un servidor anterior ignora la cabecera, así que los dos repos se despliegan en cualquier orden. Un reintento que trae otra prioridad recibe el ticket ya creado, con la prioridad del primer intento.

24. **Los comprobantes que llegan por WhatsApp se bajan en memoria, nunca a disco, y el token de Meta solo viaja a hosts permitidos.** Orden M1 del plan vigente (2026-12-08), primera pieza del lado del bot de la bandeja de comprobantes (cgho-ops, su decisión #74). `services/media/MediaReceiver` atiende los mensajes con archivo con las revisiones de la más barata a la más cara: ya atendido (un reintento o el reproceso de B7) no se repite; límite por trabajador y por hora (`MEDIA_MAX_PER_HOUR`, avisa una sola vez); el tipo que dice el mensaje; los datos del archivo en Meta (tipo y tamaño **antes de bajar**); y la descarga, que **comprueba que la URL es `https` y su host está en `META_MEDIA_ALLOWED_HOSTS` antes de mandar el token**, corta en `MEDIA_MAX_BYTES` mientras llega y compara el SHA-256 con el que dijo Meta. Solo una imagen o un documento JPG, PNG, PDF o XML pasa; a un sticker, audio o video **se le contesta qué se acepta** en vez de ignorarlo. Cada intento deja su fila en `media_intakes` (bitácora como `ticket_creations`, decisión #20; `raw_message_id` único, también rechazos y fallas) y la bitácora nunca tumba el flujo. **Pendiente de confirmar con un mensaje real:** el host de descarga (de inicio `lookaside.fbsbx.com`) y si Meta manda el SHA en hexadecimal o en base64 (hoy se aceptan los dos). Subir el archivo y la conversación (cliente y tipo) son M2 y M3; la lectura con el modelo, M4.

## Estructura del repositorio

```
whatsapp-bot/
├── api/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── main.py
│   ├── config.py
│   ├── database.py
│   ├── routes/
│   │   └── webhook.py          # dispatcher Cloud API — GET (verify) + POST /webhook
│   ├── models/
│   │   ├── base.py              # Base declarativa, aparte para que Alembic no cargue Settings
│   │   ├── orm.py               # Worker, RawMessage, TicketCreation, MediaIntake — únicamente
│   │   └── schemas.py           # Pydantic: extracción, replies interactivos
│   ├── services/
│   │   ├── inbox.py              # procesa un mensaje ya guardado; processed_at y reproceso al arrancar (decisión #10)
│   │   ├── media/                # comprobantes por WhatsApp: revisar y bajar en memoria; bitácora media_intakes (decisión #24)
│   │   ├── meta/                 # cliente Graph API: texto, listas, botones
│   │   ├── llm/                  # extracción — interfaz única, proveedor intercambiable.
│   │   │                         # entities.py: regla verbatim (decisión #19)
│   │   ├── buffer/               # debounce genérico sobre Redis (TTL por llave)
│   │   ├── conversation/         # orquesta el flujo post-buffer (cliente, prioridad, creación).
│   │   │                         # description.py: arma la descripción (entidades + crudo)
│   │   ├── ticket_system/        # client.py: cliente HTTP hacia /internal del sistema de
│   │   │                         # tickets. sync.py: poll de /internal/workers (decisión #15)
│   │   └── alerts/               # eventos de alerta de Meta → check de healthchecks.io (decisión #22)
│   └── core/
│       └── security.py          # firma X-Hub-Signature-256 + header de token interno saliente
├── scripts/                      # prueba de humo del despliegue (solo stdlib, corre en la VM)
│   ├── smoke_test.py             # HTTPS público -> proxy -> contenedor real, flujo completo
│   └── meta_sink.py              # recibe la salida hacia Graph API en vez de mandarla a Meta
├── db/
│   └── migrations/
├── docker-compose.yml            # desarrollo: solo `api` — NO define db/redis, se une a `cgho_net` externa
├── docker-compose.prod.yml       # producción: la imagen de GHCR, sin bind mount
├── docker-compose.test.yml       # postgres/redis desechables, solo para correr pruebas
├── .github/workflows/            # pruebas en cada push y PR; la imagen, solo si pasan
├── .env.example
├── docs/
│   ├── PLAN-AUDITORIA-2026-11.md # plan vigente (órdenes B* y M*)
│   ├── whatsapp-webhook-reference.md
│   └── bot-diseno-flujo-cliente.md  # diseño inicial; lo vigente son las decisiones de este archivo
└── CLAUDE.md
```

## Flujo end-to-end (v1)

1. Webhook recibe mensaje → valida firma de Meta → valida whitelist (`workers`) → guarda `raw_message` (idempotente por `wamid`, decisión #10) → responde 200. El procesamiento sale en segundo plano y marca `processed_at` al terminar; lo que se quedó sin marcar por una caída se reprocesa al arrancar.
2. Buffer en Redis (TTL 30-60s por trabajador) agrupa mensajes consecutivos del mismo remitente.
3. Al cerrar la ventana: una llamada a `deepseek-v4-flash` genera el título **y las entidades** (con fallback determinista si falla — el fallback no trae entidades).
4. Se pregunta "¿Cliente?" (texto libre) → `GET /internal/clients/search` (máximo 9 resultados) → lista interactiva con las coincidencias + opción fija "Sin cliente" → timeout → `client_id = null` si no contesta. **Siempre se pregunta, incluso con una sola coincidencia**: escogerla automáticamente sería adivinar (decisión #5). Con cero coincidencias se pasa directo a prioridad — una lista de un solo elemento no aporta nada.
5. Se pregunta prioridad (botones alta/media/baja) → timeout 1 min → default "media".
6. `POST /internal/tickets` con `title`, `description` (entidades antepuestas al texto crudo, decisión #19), `client_id`, `priority`, `created_by` (`Worker.external_user_id`, nunca "Sistema"). El sistema de tickets deriva `department_id` por su cuenta — el bot no manda ni gestiona ese dato. Si el creador no tiene departamento (solo pasa con Dirección General), del otro lado cae en Gestión Operativa. **Desde su migración 0012, el sistema de tickets marca estos tickets con `source='whatsapp'`** para separar los que se levantan rápido por WhatsApp de los que se capturan en la web (`web`) o salen de una plantilla (`recurrente`): la web los distingue con una etiqueta en la lista y el dashboard v2 del otro lado los contará por origen. Lo escribe el servidor al ver por dónde entró la petición, así que **el bot no manda ese campo ni lo conoce**, y el contrato de este paso no cambió. No agregarlo al payload.
7. Se registra el intento en `ticket_creations` y se vinculan los `raw_messages` del bloque (decisión #20); recién entonces se limpia la sesión y se confirma al trabajador con `ticket_number` (ej. "Ticket #482 creado"), no el UUID. Si la creación falló, se registra igual, se le avisa y se le reofrecen los botones para reintentar durante 15 minutos (decisión #21). El reintento manda la misma `Idempotency-Key` y un doble toque no crea dos tickets (decisión #23).

Aparte del flujo por mensaje: un task del `lifespan` hace poll cada `WORKER_SYNC_INTERVAL_SECONDS` (default 300) contra `GET /internal/workers` del sistema de tickets para mantener `workers` sincronizado (decisión #15).

## Pendientes que bloquean piezas específicas

| Pendiente | Dónde se resuelve | Qué bloquea |
|---|---|---|
| ~~Endpoints `/internal` del sistema de tickets~~ | — | **Resuelto.** `GET /internal/clients/search`, `POST /internal/tickets` y `GET /internal/workers` ya existen y están probados de punta a punta |
| ~~Red Docker compartida `cgho_net`~~ | — | **Resuelto.** El diagnóstico original era incorrecto: no faltaba `external: true` del otro lado, faltaba `name: cgho_net` en el compose de cgho-ops, que es el dueño de la red y la crea. Aquí sigue siendo `external: true`. Consecuencia: cgho-ops se levanta primero |
| Formato real de los números de WhatsApp de los trabajadores | Producción | Confirmar la regla de match por últimos 10 dígitos (decisión #18) contra números reales cuando el número de Cloud API esté verificado |
| Verificación de Meta Business Manager (requiere sitio web activo) | Dominio `cghocontadores.mx` | Alta del número definitivo de WhatsApp Cloud API. **Desde el 2026-11-12 hay un número disponible para pruebas reales**: las verificaciones con teléfono del plan vigente ya no esperan esto |
| Decidir si se usa Cloudflare Tunnel (decisión #17, en revisión) | Diagnóstico del servidor de producción | Nada hoy: el webhook entra por el Caddy de cgho-ops. Si se adopta, hace falta que `cghocontadores.mx` (o un subdominio) tenga su DNS en Cloudflare |

## Fases

```
Fase 0 — Restructuración: eliminar Ticket/Client/Department locales, migrar webhook y
          cliente de salida de Twilio a Cloud API, arreglar manejo de config/.env,
          separar docker-compose sin duplicar db/redis
Fase 1 — Webhook Cloud API + whitelist + raw_messages (equivalente a la Fase 1 anterior,
          reescrita para el nuevo proveedor)
Fase 2 — Buffer en Redis + extracción LLM (título, fallback determinista)
Fase 3 — Flujo conversacional: confirmación de cliente + prioridad + creación de ticket
          vía API del sistema de tickets
Fase 4 — Manejo de eventos de alerta de Meta (account_update, phone_number_quality_update,
          security) a canal separado; eventos informativos solo a log
```

**v1.5 (no antes):** posible sugerencia de `recur_template_id` cuando esa función exista del lado del sistema de tickets — siempre como sugerencia a confirmar por el trabajador, nunca asignación automática sin confirmación.

## Fuera de alcance (v1 del bot)

Interfaz de gestión de tickets, dashboard ejecutivo, chat interno (no aplica, nunca se planteó aquí), asignación automática de prioridad o cliente sin confirmación del trabajador.

## Notas históricas

La primera versión de este repo (abril 2026, un solo commit) usaba Twilio WhatsApp Sandbox y modelaba tickets/clientes/departamentos localmente. Se abandonó ese enfoque por dos razones: (1) el cambio a Cloud API directa evita el cargo adicional de Twilio; (2) modelar tickets en este repo duplicaba por completo el sistema de tickets ya construido, con el riesgo de que ambos modelos divergieran con el tiempo. El manejo de variables de entorno de esa versión tenía tres mecanismos redundantes que no se comunicaban entre sí — de ahí la decisión #12 de arriba.