import httpx

from config import Settings
from core.security import internal_auth_header
from models.schemas import (
    ClientSearchResult,
    CreatedIntake,
    CreatedTicket,
    StoredIntakeFile,
    WorkerSync,
)


class IntakeError(Exception):
    """El sistema de tickets no aceptó el comprobante. `detail` es su texto en español
    (un 413 o un 422), o la falla de red; va tal cual a la bitácora."""

    def __init__(self, detail: str, status_code: int | None = None):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def _error_detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
    except Exception:
        detail = None
    if isinstance(detail, str):
        return f"{response.status_code}: {detail}"
    return f"{response.status_code}: {response.text[:300]}"


class TicketSystemClient:
    """Cliente HTTP hacia la API de CGHO Sistema de Tickets.

    Todo va contra el grupo `/internal`, que se autentica con el token de
    servicio compartido y no con el JWT de un usuario humano. Ese token
    autentica la *llamada*; el *actor* de lo que se escribe se declara
    explícitamente en cada request (`created_by`).
    """

    def __init__(self, base_url: str, internal_api_token: str):
        self._base_url = base_url.rstrip("/")
        self._headers = internal_auth_header(internal_api_token)

    async def search_clients(self, query: str) -> list[ClientSearchResult]:
        """Máximo 9 coincidencias — el décimo lugar de la lista interactiva de
        WhatsApp lo ocupa la opción fija "Sin cliente" que arma el orquestador."""
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                f"{self._base_url}/internal/clients/search",
                params={"q": query},
                headers=self._headers,
            )
            response.raise_for_status()
            return [
                ClientSearchResult(**item) for item in response.json()["matches"]
            ]

    async def create_ticket(
        self,
        title: str,
        description: str,
        priority: str,
        created_by: str,
        client_id: str | None,
        idempotency_key: str | None = None,
    ) -> CreatedTicket:
        """El departamento no se manda: lo deriva el sistema de tickets a
        partir de `created_by` (ver CLAUDE.md, decisión #8).

        `idempotency_key` viaja como cabecera `Idempotency-Key` (decisión #23):
        con la misma llave el sistema de tickets no crea un segundo ticket y
        responde `200` con el que ya existe, en vez de `201`. Los dos son
        éxito. Un servidor que no conoce la cabecera la ignora."""
        headers = dict(self._headers)
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                f"{self._base_url}/internal/tickets",
                json={
                    "title": title,
                    "description": description,
                    "priority": priority,
                    "created_by": created_by,
                    "client_id": client_id,
                },
                headers=headers,
            )
            response.raise_for_status()
            if response.status_code not in (200, 201):
                raise httpx.HTTPStatusError(
                    f"Respuesta inesperada {response.status_code} de POST /internal/tickets",
                    request=response.request,
                    response=response,
                )
            return CreatedTicket(**response.json())

    # -- Bandeja de comprobantes (orden M2; su pareja es la F1 de cgho-ops) --------

    async def upload_intake_file(self, content: bytes) -> StoredIntakeFile:
        """`PUT /internal/finance/intake-files` con el archivo como cuerpo crudo (sin
        multipart). El otro lado detecta el tipo por el contenido y corta en su tope."""
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.put(
                    f"{self._base_url}/internal/finance/intake-files",
                    content=content,
                    headers={**self._headers, "Content-Type": "application/octet-stream"},
                )
        except httpx.HTTPError as exc:
            raise IntakeError(f"subir el archivo: {exc}") from exc
        if response.status_code != 200:
            raise IntakeError(_error_detail(response), response.status_code)
        return StoredIntakeFile(**response.json())

    async def create_intake(
        self,
        *,
        external_ref: str,
        submitted_by: str,
        sha256: str,
        filename: str,
        kind_hint: str = "desconocido",
        client_id: str | None = None,
        caption: str | None = None,
        extraction: dict | None = None,
    ) -> CreatedIntake:
        """`POST /internal/finance/intakes`. `201` = se creó; `200` = ya existía un
        borrador de ese mensaje (`external_ref`, el `wamid`): los dos son éxito, así
        que reintentar es seguro."""
        body = {
            "source": "whatsapp",
            "external_ref": external_ref,
            "submitted_by": submitted_by,
            "client_id": client_id,
            "kind_hint": kind_hint,
            "file": {"sha256": sha256, "filename": filename},
            "caption": caption,
            "extraction": extraction,
        }
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(
                    f"{self._base_url}/internal/finance/intakes",
                    json=body,
                    headers=self._headers,
                )
        except httpx.HTTPError as exc:
            raise IntakeError(f"crear el borrador: {exc}") from exc
        if response.status_code not in (200, 201):
            raise IntakeError(_error_detail(response), response.status_code)
        return CreatedIntake(**response.json())

    async def list_workers(self) -> list[WorkerSync]:
        """Roster completo de trabajadores con teléfono, para el poll de la
        whitelist (ver CLAUDE.md, decisión #15)."""
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                f"{self._base_url}/internal/workers",
                headers=self._headers,
            )
            response.raise_for_status()
            return [WorkerSync(**item) for item in response.json()["workers"]]


def get_ticket_system_client(settings: Settings) -> TicketSystemClient:
    return TicketSystemClient(
        base_url=settings.ticket_system_base_url,
        internal_api_token=settings.internal_api_token,
    )
