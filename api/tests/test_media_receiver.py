"""
Comprobantes por WhatsApp, orden M1: del mensaje de imagen o documento al archivo
en memoria, con su fila en `media_intakes`.

El cliente de Meta es el real, con sus peticiones interceptadas por `pytest-httpx`:
así se prueba de verdad que un host fuera de la lista no recibe el token. La
bitácora es la real (`services/media/deps.py`), sobre filas con commit que se
borran al final, como en test_inbox.py.
"""

import hashlib
import json
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest_asyncio
from sqlalchemy import select

from config import get_settings
from database import AsyncSessionLocal
from models.orm import MediaIntake, RawMessage, Worker
from services.inbox import message_body
from services.media import (
    MediaReceiver,
    media_already_handled,
    parse_media,
    record_media_intake,
)
from services.media.receiver import DOWNLOAD_FAILED_TEXT, RATE_LIMIT_TEXT, rejected_text
from services.meta.client import MetaClient

FIXTURES = Path(__file__).parent / "fixtures" / "webhook_payloads"
API_VERSION = "v26.0"
ALLOWED_HOST = "lookaside.fbsbx.com"
JPEG = b"\xff\xd8\xff\xe0" + b"comprobante de prueba"


def _fixture_message(name: str) -> dict:
    payload = json.loads((FIXTURES / name).read_text())
    return payload["entry"][0]["changes"][0]["value"]["messages"][0]


class FakeSettings:
    media_max_bytes = 1024
    media_max_per_hour = 20


class SpyMeta(MetaClient):
    """El cliente real para archivos; los textos al trabajador se registran."""

    def __init__(self):
        super().__init__(
            access_token="test-token",
            phone_number_id="123456123",
            api_version=API_VERSION,
            media_allowed_hosts=frozenset({ALLOWED_HOST}),
        )
        self.sent: list[str] = []

    async def send_text(self, to: str, body: str) -> None:
        self.sent.append(body)


@pytest_asyncio.fixture
async def worker_comiteado():
    worker = Worker(
        phone_number=f"52155{uuid.uuid4().int % 100000000:08d}",
        name="Trabajador de comprobantes",
        is_active=True,
        external_user_id=uuid.uuid4(),
    )
    async with AsyncSessionLocal() as db:
        db.add(worker)
        await db.commit()
        await db.refresh(worker)

    yield worker

    async with AsyncSessionLocal() as db:
        ids = select(RawMessage.id).where(RawMessage.worker_id == worker.id)
        await db.execute(MediaIntake.__table__.delete().where(MediaIntake.raw_message_id.in_(ids)))
        await db.execute(RawMessage.__table__.delete().where(RawMessage.worker_id == worker.id))
        await db.execute(Worker.__table__.delete().where(Worker.id == worker.id))
        await db.commit()


async def _store(worker: Worker, message: dict) -> dict:
    """La fila de `raw_messages` que deja el webhook, con un wamid propio."""
    message = {**message, "id": f"{message['id']}.{uuid.uuid4().hex[:8]}"}
    async with AsyncSessionLocal() as db:
        db.add(
            RawMessage(
                worker_id=worker.id,
                wamid=message["id"],
                body=message_body(message),
                payload=message,
            )
        )
        await db.commit()
    return message


def _receiver(redis_client, meta: SpyMeta, settings=None) -> MediaReceiver:
    return MediaReceiver(
        redis=redis_client,
        settings=settings or FakeSettings(),
        meta=meta,
        already_handled=media_already_handled,
        record=record_media_intake,
    )


def _media_info(httpx_mock, media_id: str, *, url=None, size=None, mime="image/jpeg", sha=None):
    httpx_mock.add_response(
        url=f"https://graph.facebook.com/{API_VERSION}/{media_id}",
        json={
            "url": url or f"https://{ALLOWED_HOST}/whatsapp_business/attachments/?mid={media_id}",
            "mime_type": mime,
            "sha256": sha if sha is not None else hashlib.sha256(JPEG).hexdigest(),
            "file_size": size if size is not None else len(JPEG),
            "id": media_id,
        },
    )


async def _row(wamid: str) -> MediaIntake | None:
    async with AsyncSessionLocal() as db:
        return (
            await db.execute(
                select(MediaIntake)
                .join(RawMessage, RawMessage.id == MediaIntake.raw_message_id)
                .where(RawMessage.wamid == wamid)
            )
        ).scalar_one_or_none()


# -- Parseo ------------------------------------------------------------------------


def test_parseo_de_imagen_documento_y_sticker():
    image = parse_media(_fixture_message("messages_image.json"))
    assert (image.kind, image.media_id, image.mime_type) == ("image", "MEDIA_IMAGE_1", "image/jpeg")
    assert image.caption == "Ya pagó, mando la transferencia"
    assert image.filename is None

    no_caption = parse_media(_fixture_message("messages_image_no_caption.json"))
    assert no_caption.caption is None

    document = parse_media(_fixture_message("messages_document_pdf.json"))
    assert (document.kind, document.filename) == ("document", "recibo-luz.pdf")
    assert document.mime_type == "application/pdf"

    sticker = parse_media(_fixture_message("messages_sticker.json"))
    assert (sticker.kind, sticker.mime_type) == ("sticker", "image/webp")

    assert parse_media({"type": "image", "image": {}}) is None  # sin id: nada seguro que hacer


def test_el_cuerpo_de_un_comprobante_es_su_pie_de_foto():
    assert message_body(_fixture_message("messages_image.json")) == "Ya pagó, mando la transferencia"
    assert message_body(_fixture_message("messages_image_no_caption.json")) == ""
    assert message_body(_fixture_message("messages_document_pdf.json")) == "Recibo de luz"


# -- El receptor ---------------------------------------------------------------------


async def test_una_imagen_se_baja_y_queda_recibida(httpx_mock, redis_client, worker_comiteado):
    message = await _store(worker_comiteado, _fixture_message("messages_image.json"))
    _media_info(httpx_mock, "MEDIA_IMAGE_1")
    httpx_mock.add_response(
        url=f"https://{ALLOWED_HOST}/whatsapp_business/attachments/?mid=MEDIA_IMAGE_1",
        content=JPEG,
    )
    meta = SpyMeta()

    received = await _receiver(redis_client, meta).handle(worker_comiteado.phone_number, message)

    assert received is not None
    assert received.content == JPEG
    assert received.mime_type == "image/jpeg"
    assert meta.sent == []  # contestarle es M3
    row = await _row(message["id"])
    assert row.status == "received"
    assert row.sha256 == hashlib.sha256(JPEG).hexdigest()
    assert row.size_bytes == len(JPEG)
    assert row.media_id == "MEDIA_IMAGE_1"


async def test_un_sticker_se_rechaza_sin_pedirle_nada_a_meta(
    httpx_mock, redis_client, worker_comiteado
):
    message = await _store(worker_comiteado, _fixture_message("messages_sticker.json"))
    meta = SpyMeta()

    assert await _receiver(redis_client, meta).handle(worker_comiteado.phone_number, message) is None

    assert httpx_mock.get_requests() == []
    assert meta.sent == [rejected_text(FakeSettings.media_max_bytes)]
    row = await _row(message["id"])
    assert row.status == "rejected"
    assert "image/webp" in row.error


async def test_un_archivo_que_meta_dice_grande_no_se_baja(
    httpx_mock, redis_client, worker_comiteado
):
    message = await _store(worker_comiteado, _fixture_message("messages_document_pdf.json"))
    _media_info(httpx_mock, "MEDIA_DOC_1", mime="application/pdf", size=5000)
    meta = SpyMeta()

    assert await _receiver(redis_client, meta).handle(worker_comiteado.phone_number, message) is None

    assert len(httpx_mock.get_requests()) == 1  # solo los datos, sin descarga
    assert meta.sent == [rejected_text(FakeSettings.media_max_bytes)]
    assert (await _row(message["id"])).status == "rejected"


async def test_un_archivo_que_crece_al_bajarlo_se_corta(httpx_mock, redis_client, worker_comiteado):
    """Meta dijo que era chico (o no lo dijo), pero llega más: el tope corta igual."""
    message = await _store(worker_comiteado, _fixture_message("messages_image.json"))
    _media_info(httpx_mock, "MEDIA_IMAGE_1", size=10)
    httpx_mock.add_response(
        url=f"https://{ALLOWED_HOST}/whatsapp_business/attachments/?mid=MEDIA_IMAGE_1",
        content=b"x" * 5000,
    )
    meta = SpyMeta()

    assert await _receiver(redis_client, meta).handle(worker_comiteado.phone_number, message) is None

    row = await _row(message["id"])
    assert row.status == "rejected"
    assert "too_large" in row.error


async def test_un_host_fuera_de_la_lista_no_recibe_el_token(
    httpx_mock, redis_client, worker_comiteado
):
    message = await _store(worker_comiteado, _fixture_message("messages_image.json"))
    _media_info(httpx_mock, "MEDIA_IMAGE_1", url="https://evil.example.com/robado")
    meta = SpyMeta()

    assert await _receiver(redis_client, meta).handle(worker_comiteado.phone_number, message) is None

    hosts = [request.url.host for request in httpx_mock.get_requests()]
    assert hosts == ["graph.facebook.com"]  # nunca se le habló a evil.example.com
    assert meta.sent == [DOWNLOAD_FAILED_TEXT]
    row = await _row(message["id"])
    assert row.status == "failed"
    assert "host_not_allowed" in row.error


async def test_un_sha_distinto_deja_el_intento_fallido(httpx_mock, redis_client, worker_comiteado):
    message = await _store(worker_comiteado, _fixture_message("messages_image.json"))
    _media_info(httpx_mock, "MEDIA_IMAGE_1", sha="0" * 64)
    httpx_mock.add_response(
        url=f"https://{ALLOWED_HOST}/whatsapp_business/attachments/?mid=MEDIA_IMAGE_1",
        content=JPEG,
    )
    meta = SpyMeta()

    assert await _receiver(redis_client, meta).handle(worker_comiteado.phone_number, message) is None

    row = await _row(message["id"])
    assert row.status == "failed"
    assert "sha_mismatch" in row.error


async def test_el_mismo_mensaje_dos_veces_se_baja_una(httpx_mock, redis_client, worker_comiteado):
    """Un reintento de Meta que llega por otra vía, o el reproceso al arrancar (B7)."""
    message = await _store(worker_comiteado, _fixture_message("messages_image.json"))
    _media_info(httpx_mock, "MEDIA_IMAGE_1")
    httpx_mock.add_response(
        url=f"https://{ALLOWED_HOST}/whatsapp_business/attachments/?mid=MEDIA_IMAGE_1",
        content=JPEG,
    )
    receiver = _receiver(redis_client, SpyMeta())

    first = await receiver.handle(worker_comiteado.phone_number, message)
    second = await receiver.handle(worker_comiteado.phone_number, message)

    assert first is not None and second is None
    assert len(httpx_mock.get_requests()) == 2  # datos y descarga, una sola vez
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(MediaIntake).where(MediaIntake.worker_id == worker_comiteado.id))).scalars().all()
    assert len(rows) == 1


async def test_el_limite_por_hora_avisa_una_vez(httpx_mock, redis_client, worker_comiteado):
    class TwoPerHour(FakeSettings):
        media_max_per_hour = 2

    meta = SpyMeta()
    receiver = _receiver(redis_client, meta, TwoPerHour())
    stickers = [
        await _store(worker_comiteado, _fixture_message("messages_sticker.json")) for _ in range(4)
    ]

    for message in stickers:
        await receiver.handle(worker_comiteado.phone_number, message)

    # Los dos primeros se rechazan por tipo; el tercero pasa el límite y avisa; el
    # cuarto ya no recibe respuesta.
    rejected = rejected_text(FakeSettings.media_max_bytes)
    assert meta.sent == [rejected, rejected, RATE_LIMIT_TEXT]
    assert (await _row(stickers[3]["id"])).error == "límite por hora"


async def test_la_bitacora_que_falla_no_tumba_el_flujo(httpx_mock, redis_client, worker_comiteado):
    message = await _store(worker_comiteado, _fixture_message("messages_sticker.json"))
    meta = SpyMeta()
    receiver = MediaReceiver(
        redis=redis_client,
        settings=FakeSettings(),
        meta=meta,
        already_handled=AsyncMock(return_value=False),
        record=AsyncMock(side_effect=RuntimeError("base caída")),
    )

    assert await receiver.handle(worker_comiteado.phone_number, message) is None
    assert meta.sent == [rejected_text(FakeSettings.media_max_bytes)]


def test_los_ajustes_de_medios_tienen_defaults():
    settings = get_settings()
    assert settings.media_allowed_hosts == frozenset({"lookaside.fbsbx.com"})
    assert settings.media_max_bytes == 10 * 1024 * 1024
    assert settings.media_max_per_hour == 20
