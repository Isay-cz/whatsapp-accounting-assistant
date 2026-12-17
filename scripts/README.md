# scripts/ — prueba de humo del despliegue

Verifican el bot **ya desplegado**, desde afuera: los requests entran por
HTTPS público, pasan por el reverse proxy y llegan al contenedor real.

Es la capa que falta sobre `api/tests/`:

| | entra por | Meta | DeepSeek | Sistema de tickets |
|---|---|---|---|---|
| `pytest` (normal) | ASGI, en proceso | mock | mock | mock |
| `pytest -m live` | ASGI, en proceso | mock | **real** | **real** |
| `scripts/smoke_test.py` | **HTTPS público → proxy → contenedor** | sink local | **real** | **real** |

Lo que solo esta capa detecta: un alias de red equivocado, una ruta de proxy
faltante, un contenedor que arrancó con una variable distinta a la que creías.
(Un `META_APP_SECRET` vacío ya no llega hasta aquí: el bot no arranca sin él.) Nada de eso es visible desde pytest, y todo rompe el bot
en producción.

## Archivos

- **`smoke_test.py`** — corre en la VM (solo stdlib de Python 3, más acceso al
  socket de Docker). Es el que se invoca.
- **`meta_sink.py`** — recibe lo que el bot manda hacia Graph API y lo guarda
  en memoria, en vez de mandarlo por WhatsApp. Corre como contenedor en
  `cgho_net`; lo levanta `smoke_test.py setup`.

## Uso

```bash
scp -i ~/.ssh/<llave> scripts/*.py <usuario>@<vm>:~/whatsapp-accounting-assistant/scripts/
ssh -i ~/.ssh/<llave> <usuario>@<vm>

cd ~/whatsapp-accounting-assistant/scripts
python3 smoke_test.py all              # setup + verificaciones + teardown
python3 smoke_test.py all --skip-flow  # solo conectividad: no gasta DeepSeek ni crea tickets
python3 smoke_test.py all --keep       # deja el sink arriba para inspeccionarlo
```

Los subcomandos por separado (`setup`, `run`, `teardown`) sirven para iterar:
`setup` una vez, `run` las veces que haga falta, `teardown` al final. `setup`
espera a que el bot responda por el proxy; si no responde, muestra sus últimas
líneas de log. Con `all`, `teardown` corre aunque `setup` falle.

En una máquina de desarrollo se puede correr contra los stacks locales con
`--bot-dir`, `--ops-dir` y `--base-url http://localhost`. Detén antes el stack
de `docker-compose.test.yml`: el script encuentra Postgres y Redis por nombre y
podría tomar los de prueba.

## Qué verifica

**Preflight** — los cinco contenedores arriba, el bot con `META_APP_SECRET`,
`META_VERIFY_TOKEN` y `META_GRAPH_BASE_URL` en su entorno, el proxy ruteando
hacia el bot, y un trabajador activo con `external_user_id` en la whitelist.

**1 · Conectividad** (sin efectos secundarios, con un número que no está en la
whitelist) — handshake `GET /webhook` con token correcto, equivocado, vacío y
sin `hub.challenge`; `POST` sin firma, con firma inválida y con el cuerpo
alterado después de firmar; y que un número no autorizado reciba 200 pero no
deje nada en `raw_messages`.

**2 · Flujo completo** — tres mensajes firmados por HTTPS → dedup por `wamid`
→ `raw_messages` → cierre del debounce → título y entidades de DeepSeek real →
búsqueda de clientes contra `/internal` → prioridad → **ticket real**. Después
verifica las dos bases: `ticket_creations` con los tres mensajes vinculados
(decisión #20), y del otro lado que el ticket exista con el `created_by`
correcto, la descripción con el texto crudo y el departamento derivado
server-side (decisión #8).

**3 · Comprobante** (orden M5) — `smoke_test.py` arma el PDF de ejemplo con
`sample_receipt.py`, que va junto a él (sin datos reales; la imagen ya no trae
`tests/` desde B13, por eso se copia `scripts/*.py` completo), se lo deja al sink y manda un mensaje `document` firmado con su `id`. El bot pide los
datos del archivo al sink como se los pediría a Meta, lo baja (el sink registra
que llegó con el token), lo sube al sistema de tickets y pregunta cliente
(«Sin cliente») y tipo («No sé»). Verifica `media_intakes` y el borrador en
`finance_intakes`: mismo número, a nombre del trabajador, mismo SHA-256, tipo y
tamaño releídos allá. Si la lectura con el modelo está prendida (M4), lo anota.
`--skip-media` salta esta fase.

El sink sirve el archivo en su propio `http`. El bot solo manda el token a una
URL `https` de `META_MEDIA_ALLOWED_HOSTS` **o del mismo origen que
`META_GRAPH_BASE_URL`**, que es justo el sink: ahí el token ya viaja en cada
llamada. No hay que abrir la lista ni aceptar `http` en general.

## Requisitos del entorno

1. **Ruta del proxy hacia el bot.** El bot no publica puertos (decisión #17).
   La vía es el Caddy del stack de cgho-ops, que ya administra el certificado
   (Cloudflare Tunnel sigue sin decidirse: CLAUDE.md, decisión #17):

   ```caddy
   @bot path /bot/webhook /bot/health
   handle @bot {
       uri strip_prefix /bot
       reverse_proxy bot-api:8000
   }
   handle /bot/* {
       respond 404
   }
   ```

   Solo pasan el webhook y el health; lo demás del bot responde 404 (orden O1
   del plan de cgho-ops).

   `bot-api` es el alias del bot en `cgho_net` — **no** `api`, que en esa red
   resuelve indistintamente a este contenedor o al del sistema de tickets,
   porque los dos composes llaman `api` a su servicio.

2. **`META_APP_SECRET` y `META_VERIFY_TOKEN` con valor.** No hacen falta
   credenciales de Meta reales, pero sí que no estén vacíos: con un App Secret
   vacío el HMAC es calculable por cualquiera y el webhook queda abierto.
   `setup` genera valores si los encuentra vacíos.

3. **`META_GRAPH_BASE_URL` apuntando al sink.** Lo hace `setup`. La variable
   existe solo para esto: su default es Graph API y en producción se deja sin
   definir.

## Qué deja atrás

A propósito, como evidencia:

- Filas en `raw_messages` y `ticket_creations` con `wamid` `wamid.smoke.<id>.*`
- **Un ticket real** en el sistema de tickets, con marcador de prueba,
  prioridad baja y sin cliente — para que no encabece la cola de nadie ni se
  cuelgue del historial de un cliente real
- ~US$0.001 de DeepSeek
- **Un borrador en la bandeja de Finanzas** (`/finanzas/bandeja`), sin cliente,
  «desconocido» y con el marcador en el pie de foto; Finanzas lo descarta.
  Filas en `raw_messages` y `media_intakes` con `wamid` `wamid.smoke.<id>.media`

`teardown` restaura el `.env` y quita el sink, pero no borra nada de eso.

**`teardown` no revierte `META_APP_SECRET` ni `META_VERIFY_TOKEN`.** Si `setup`
los generó fue porque estaban vacíos, y vacíos no son "el estado anterior" sino
un despliegue abierto: el HMAC de un App Secret vacío lo calcula cualquiera y el
handshake de verificación lo completa cualquiera. El resto del `.env` sí vuelve
como estaba, incluidos los placeholders de `META_ACCESS_TOKEN` /
`META_PHONE_NUMBER_ID` y el `META_GRAPH_BASE_URL` que apuntaba al sink.

## Supuestos

Está pensado para una VM de prueba: asume que nadie más le está mandando
mensajes al bot mientras corre, porque limpia las llaves de Redis del teléfono
que usa antes de empezar.

Lee la base de Redis que indica el `REDIS_URL` del bot, no la 0, y entra con
el usuario y la contraseña de esa misma URL si los trae (cuando el Redis
compartido tenga usuarios, orden O4 de cgho-ops). Vale la pena
saberlo si algún día se depura a mano: `redis-cli` sin `-n` habla con la 0, y
ahí las llaves `bot:*` no existen — no da error, devuelve vacío, así que una
verificación del tipo "la sesión se limpió" pasaría sin haber mirado nunca una
sesión.
