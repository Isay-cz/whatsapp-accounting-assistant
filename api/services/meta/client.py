import base64
import hashlib
import hmac
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from config import Settings

GRAPH_BASE_URL = "https://graph.facebook.com"

# Límites de los mensajes interactivos, según la documentación de Cloud API.
# Con un texto más largo Meta rechaza el mensaje completo, así que quien arma
# las opciones recorta antes (`truncate`) y este cliente se niega a mandar lo
# que no cabe: que falle en las pruebas y no contra Meta.
BUTTON_TITLE_MAX = 20
LIST_ROW_TITLE_MAX = 24
LIST_ROW_DESCRIPTION_MAX = 72


# Tiempo para bajar un archivo de Meta: diez megas por una red lenta.
MEDIA_DOWNLOAD_TIMEOUT_SECONDS = 30.0


@dataclass(frozen=True)
class MediaInfo:
    """Lo que Graph API dice de un archivo recibido (`GET /{media_id}`)."""

    url: str
    mime_type: str | None
    sha256: str | None
    file_size: int | None


class MediaError(Exception):
    """No se pudo obtener un archivo de Meta. `reason` es la causa, para la bitácora:
    `host_not_allowed`, `too_large`, `sha_mismatch`, `bad_response` o `http`."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def sha256_matches(expected: str | None, digest: bytes) -> bool:
    """El SHA-256 que dice Meta contra el del archivo bajado.

    Meta no documenta con claridad si lo manda en hexadecimal o en base64 (los
    ejemplos traen ambos), así que se aceptan las dos formas. **Confirmar con un
    mensaje real** cuál llega. Sin el dato no hay contra qué comparar: se da por
    bueno y lo que vale es el SHA que calcula el sistema de tickets al guardarlo.
    """
    if not expected:
        return True
    candidate = expected.strip()
    if hmac.compare_digest(candidate.lower(), digest.hex()):
        return True
    return hmac.compare_digest(candidate, base64.b64encode(digest).decode())


def truncate(text: str, limit: int) -> str:
    """Recorta `text` a `limit` caracteres; si recortó, termina en «…»."""
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


class MetaClient:
    """Cliente async de WhatsApp Cloud API (Graph API) — texto y mensajes
    interactivos (listas, botones). Reemplaza al cliente Twilio anterior,
    que estaba roto (importaba `settings` de un módulo que solo exporta
    `get_settings()`, con atributos en mayúsculas que no existen)."""

    def __init__(
        self,
        access_token: str,
        phone_number_id: str,
        api_version: str,
        base_url: str = GRAPH_BASE_URL,
        media_allowed_hosts: frozenset[str] = frozenset(),
    ):
        self._access_token = access_token
        # A qué hosts se le manda el token para bajar un archivo (orden M1). La URL
        # la da Meta en una respuesta, pero el token es la llave de la cuenta: no
        # se le manda a cualquier dirección que llegue ahí.
        self._media_allowed_hosts = frozenset(h.lower() for h in media_allowed_hosts)
        self._phone_number_id = phone_number_id
        self._api_version = api_version
        # `base_url` existe solo para poder apuntar la salida a un receptor
        # local en pruebas de despliegue (scripts/meta_sink.py), donde todavía
        # no hay número de Cloud API verificado. El default es Meta.
        self._base_url = base_url.rstrip("/")

    @property
    def _url(self) -> str:
        return f"{self._base_url}/{self._api_version}/{self._phone_number_id}/messages"

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._access_token}"}

    async def send_text(self, to: str, body: str) -> None:
        payload = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"body": body},
        }
        await self._post(payload)

    async def send_buttons(self, to: str, body: str, options: list[dict]) -> None:
        """`options`: 1 a 3 dicts `{"id": ..., "title": ...}`. El `id` es el
        valor real (p. ej. la prioridad) que llega en `button_reply.id` —
        nunca se parsea el texto libre de la respuesta."""
        if not 1 <= len(options) <= 3:
            raise ValueError("send_buttons soporta entre 1 y 3 opciones")
        for opt in options:
            if len(opt["title"]) > BUTTON_TITLE_MAX:
                raise ValueError(
                    f"El título de un botón admite {BUTTON_TITLE_MAX} caracteres: {opt['title']!r}"
                )
        payload = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": body},
                "action": {
                    "buttons": [
                        {"type": "reply", "reply": {"id": opt["id"], "title": opt["title"]}}
                        for opt in options
                    ]
                },
            },
        }
        await self._post(payload)

    async def send_list(self, to: str, body: str, options: list[dict], button_label: str = "Elegir") -> None:
        """`options`: 1 a 10 dicts `{"id": ..., "title": ...}`, con una
        `description` opcional que WhatsApp pinta debajo del título. El `id`
        es el UUID real (p. ej. el cliente) que llega en `list_reply.id`."""
        if not 1 <= len(options) <= 10:
            raise ValueError("send_list soporta entre 1 y 10 opciones")
        rows = []
        for opt in options:
            if len(opt["title"]) > LIST_ROW_TITLE_MAX:
                raise ValueError(
                    f"El título de una fila admite {LIST_ROW_TITLE_MAX} caracteres: {opt['title']!r}"
                )
            row = {"id": opt["id"], "title": opt["title"]}
            description = opt.get("description")
            if description:
                if len(description) > LIST_ROW_DESCRIPTION_MAX:
                    raise ValueError(
                        f"La descripción de una fila admite {LIST_ROW_DESCRIPTION_MAX} "
                        f"caracteres: {description!r}"
                    )
                row["description"] = description
            rows.append(row)
        payload = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "interactive",
            "interactive": {
                "type": "list",
                "body": {"text": body},
                "action": {
                    "button": button_label,
                    "sections": [{"rows": rows}],
                },
            },
        }
        await self._post(payload)

    # -- Archivos recibidos (orden M1) ------------------------------------------

    async def get_media_info(self, media_id: str) -> MediaInfo:
        """`GET /{version}/{media_id}`: la URL temporal del archivo y sus datos."""
        url = f"{self._base_url}/{self._api_version}/{media_id}"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(url, headers=self._headers)
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPError as exc:
            raise MediaError("http", f"datos del archivo: {exc}") from exc
        except ValueError as exc:
            raise MediaError("bad_response", "datos del archivo ilegibles") from exc
        if not isinstance(data, dict) or not isinstance(data.get("url"), str):
            raise MediaError("bad_response", "Meta no regresó la URL del archivo")
        size = data.get("file_size")
        return MediaInfo(
            url=data["url"],
            mime_type=data.get("mime_type"),
            sha256=data.get("sha256"),
            file_size=int(size) if isinstance(size, (int, str)) and str(size).isdigit() else None,
        )

    def media_host_allowed(self, url: str) -> bool:
        """`https` y un host de `META_MEDIA_ALLOWED_HOSTS`, **o** el mismo origen
        (esquema, host y puerto) que `META_GRAPH_BASE_URL`: ahí el token ya viaja
        en cada llamada, así que no se le da a nadie nuevo. Es lo que deja al
        receptor de prueba (`scripts/meta_sink.py`, en `http`) servir archivos
        sin abrir la lista ni aceptar `http` en general (orden M5)."""
        parts = urlsplit(url)
        if parts.scheme == "https" and (parts.hostname or "").lower() in self._media_allowed_hosts:
            return True
        graph = urlsplit(self._base_url)
        return bool(parts.netloc) and (parts.scheme, parts.netloc.lower()) == (
            graph.scheme,
            graph.netloc.lower(),
        )

    async def download_media(
        self, url: str, max_bytes: int, expected_sha256: str | None = None
    ) -> bytes:
        """Baja el archivo en memoria, cortando en `max_bytes` mientras llega.

        **Antes de mandar el token** comprueba que la URL es `https` y que su host
        está en la lista. Al terminar compara el SHA-256 con el que dijo Meta. No
        escribe nada a disco (decisión I9 del plan: el bot no guarda archivos).
        """
        if not self.media_host_allowed(url):
            host = urlsplit(url).hostname or url
            raise MediaError("host_not_allowed", host)
        digest = hashlib.sha256()
        chunks: list[bytes] = []
        size = 0
        try:
            async with httpx.AsyncClient(timeout=MEDIA_DOWNLOAD_TIMEOUT_SECONDS) as client:
                async with client.stream("GET", url, headers=self._headers) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise MediaError("too_large", f"más de {max_bytes} bytes")
                        digest.update(chunk)
                        chunks.append(chunk)
        except httpx.HTTPError as exc:
            raise MediaError("http", f"descarga: {exc}") from exc
        if not sha256_matches(expected_sha256, digest.digest()):
            raise MediaError("sha_mismatch", f"Meta dijo {expected_sha256}")
        return b"".join(chunks)

    async def _post(self, payload: dict) -> None:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(self._url, json=payload, headers=self._headers)
            response.raise_for_status()


def get_meta_client(settings: Settings) -> MetaClient:
    return MetaClient(
        access_token=settings.meta_access_token,
        phone_number_id=settings.meta_phone_number_id,
        api_version=settings.meta_api_version,
        base_url=settings.meta_graph_base_url,
        media_allowed_hosts=settings.media_allowed_hosts,
    )
