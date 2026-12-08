"""
Orden M2: subir el comprobante y crear el borrador en el sistema de tickets.

El cliente HTTP se prueba con `pytest-httpx` (la forma exacta de las dos
peticiones); el paso completo, con el receptor de M1 y la bitácora real.
"""

import hashlib
import json
import uuid
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select

from database import AsyncSessionLocal
from models.orm import MediaIntake, RawMessage, Worker
from services.inbox import message_body
from services.media import (
    IntakeSubmitter,
    MediaReceiver,
    media_already_handled,
    record_media_intake,
    update_media_intake,
)
from services.media.receiver import MediaMessage, ReceivedMedia
from services.media.submitter import (
    NO_EXTERNAL_USER_TEXT,
    SUBMIT_FAILED_TEXT,
    filename_for,
    submitted_text,
)
from services.ticket_system.client import IntakeError, TicketSystemClient

BASE_URL = "http://ticket-system.test"
UPLOAD_URL = f"{BASE_URL}/internal/finance/intake-files"
CREATE_URL = f"{BASE_URL}/internal/finance/intakes"
JPEG = b"\xff\xd8\xff\xe0" + b"comprobante de prueba"
SHA = hashlib.sha256(JPEG).hexdigest()
STORED = {"sha256": SHA, "size_bytes": len(JPEG), "content_type": "image/jpeg"}
CREATED = {"id": "6f1c2d3e-0000-4000-8000-000000000031", "intake_number": 31, "possible_duplicate": False}
USER_ID = "11111111-1111-1111-1111-111111111111"


def _ticket_system() -> TicketSystemClient:
    return TicketSystemClient(base_url=BASE_URL, internal_api_token="token-de-prueba")


def _received(*, filename=None, caption="Ya pagó", log_id=None) -> ReceivedMedia:
    message = MediaMessage(
        wamid="wamid.M2.1",
        kind="document" if filename else "image",
        media_id="MEDIA_1",
        mime_type="image/jpeg",
        sha256=None,
        caption=caption,
        filename=filename,
    )
    return ReceivedMedia(
        intake_log_id=log_id or uuid.uuid4(),
        message=message,
        content=JPEG,
        mime_type="image/jpeg",
        sha256=SHA,
    )


class SpyMeta:
    def __init__(self):
        self.sent: list[str] = []

    async def send_text(self, to: str, body: str) -> None:
        self.sent.append(body)


def _worker(external_user_id=USER_ID) -> Worker:
    return Worker(
        id=uuid.uuid4(),
        phone_number="16315551181",
        name="Trabajador",
        is_active=True,
        external_user_id=uuid.UUID(external_user_id) if external_user_id else None,
    )


def _submitter(meta, *, worker=None, update_log=None, extractor=None) -> IntakeSubmitter:
    async def lookup(phone):
        return worker if worker is not None else _worker()

    return IntakeSubmitter(
        ticket_system=_ticket_system(),
        meta=meta,
        worker_lookup=lookup,
        update_log=update_log or AsyncMock(),
        extractor=extractor,
    )


# -- El cliente HTTP -------------------------------------------------------------------


async def test_subir_manda_el_archivo_crudo_con_el_token(httpx_mock):
    httpx_mock.add_response(url=UPLOAD_URL, method="PUT", json=STORED)

    stored = await _ticket_system().upload_intake_file(JPEG)

    assert stored.sha256 == SHA
    request = httpx_mock.get_requests()[0]
    assert request.content == JPEG
    assert request.headers["Authorization"] == "Bearer token-de-prueba"
    assert request.headers["Content-Type"] == "application/octet-stream"


@pytest.mark.parametrize("status_code", [200, 201])
async def test_crear_el_borrador_con_la_forma_del_contrato(httpx_mock, status_code):
    """`201` = se creó; `200` = ya existía ese mensaje: los dos son éxito."""
    httpx_mock.add_response(url=CREATE_URL, method="POST", status_code=status_code, json=CREATED)

    created = await _ticket_system().create_intake(
        external_ref="wamid.1",
        submitted_by=USER_ID,
        sha256=SHA,
        filename="whatsapp.jpg",
        caption="Ya pagó",
    )

    assert created.intake_number == 31
    assert json.loads(httpx_mock.get_requests()[0].content) == {
        "source": "whatsapp",
        "external_ref": "wamid.1",
        "submitted_by": USER_ID,
        "client_id": None,
        "kind_hint": "desconocido",
        "file": {"sha256": SHA, "filename": "whatsapp.jpg"},
        "caption": "Ya pagó",
        "extraction": None,
    }


async def test_un_422_trae_el_texto_del_otro_lado(httpx_mock):
    httpx_mock.add_response(
        url=CREATE_URL,
        method="POST",
        status_code=422,
        json={"detail": "El usuario indicado en submitted_by está inactivo"},
    )
    with pytest.raises(IntakeError) as err:
        await _ticket_system().create_intake(
            external_ref="wamid.1", submitted_by=USER_ID, sha256=SHA, filename="x.jpg"
        )
    assert err.value.status_code == 422
    assert "inactivo" in err.value.detail


# -- Subir y crear -------------------------------------------------------------------


async def test_sube_crea_y_confirma_con_el_numero(httpx_mock):
    httpx_mock.add_response(url=UPLOAD_URL, method="PUT", json=STORED)
    httpx_mock.add_response(url=CREATE_URL, method="POST", status_code=201, json=CREATED)
    meta = SpyMeta()
    update_log = AsyncMock()
    received = _received()

    await _submitter(meta, update_log=update_log).submit("16315551181", received)

    assert meta.sent == [submitted_text("C-31", False)]
    assert [c.kwargs.get("status") for c in update_log.await_args_list] == ["uploaded", "submitted"]
    last = update_log.await_args_list[-1].kwargs
    assert last["intake_number"] == 31
    assert last["external_intake_id"] == CREATED["id"]
    body = json.loads(httpx_mock.get_requests()[1].content)
    assert body["kind_hint"] == "desconocido" and body["client_id"] is None  # hasta M3


async def test_un_posible_duplicado_se_le_dice_al_trabajador(httpx_mock):
    httpx_mock.add_response(url=UPLOAD_URL, method="PUT", json=STORED)
    httpx_mock.add_response(
        url=CREATE_URL, method="POST", status_code=201, json={**CREATED, "possible_duplicate": True}
    )
    meta = SpyMeta()

    await _submitter(meta).submit("16315551181", _received())

    assert meta.sent == [submitted_text("C-31", True)]
    assert "repetido" in meta.sent[0]


async def test_si_el_otro_lado_rechaza_queda_fallido_y_se_avisa(httpx_mock):
    httpx_mock.add_response(url=UPLOAD_URL, method="PUT", json=STORED)
    httpx_mock.add_response(
        url=CREATE_URL, method="POST", status_code=422, json={"detail": "El cliente indicado no existe"}
    )
    meta = SpyMeta()
    update_log = AsyncMock()

    await _submitter(meta, update_log=update_log).submit("16315551181", _received())

    assert meta.sent == [SUBMIT_FAILED_TEXT]
    last = update_log.await_args_list[-1].kwargs
    assert last["status"] == "failed"
    assert "no existe" in last["error"]
    assert len(httpx_mock.get_requests()) == 2  # sin reintento automático


async def test_si_no_sube_no_se_intenta_crear(httpx_mock):
    httpx_mock.add_response(
        url=UPLOAD_URL, method="PUT", status_code=413, json={"detail": "El comprobante pasa de 10 MB"}
    )
    meta = SpyMeta()

    await _submitter(meta).submit("16315551181", _received())

    assert meta.sent == [SUBMIT_FAILED_TEXT]
    assert [r.method for r in httpx_mock.get_requests()] == ["PUT"]


async def test_sin_persona_del_otro_lado_no_se_sube_nada(httpx_mock):
    meta = SpyMeta()
    update_log = AsyncMock()

    await _submitter(meta, worker=_worker(external_user_id=None), update_log=update_log).submit(
        "16315551181", _received()
    )

    assert httpx_mock.get_requests() == []
    assert meta.sent == [NO_EXTERNAL_USER_TEXT]
    assert update_log.await_args.kwargs["status"] == "failed"


def test_el_nombre_del_archivo():
    assert filename_for(_received(filename="recibo-luz.pdf")) == "recibo-luz.pdf"
    assert filename_for(_received()) == f"whatsapp-{SHA[:10]}.jpg"


# -- De punta a punta con la bitácora real ----------------------------------------------


@pytest_asyncio.fixture
async def worker_comiteado():
    worker = Worker(
        phone_number=f"52155{uuid.uuid4().int % 100000000:08d}",
        name="Trabajador de M2",
        is_active=True,
        external_user_id=uuid.UUID(USER_ID),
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


async def test_de_la_foto_al_borrador_con_la_bitacora(httpx_mock, redis_client, worker_comiteado):
    from services.meta.client import MetaClient

    class Meta(MetaClient):
        sent: list[str] = []

        async def send_text(self, to, body):
            self.sent.append(body)

    meta = Meta(
        access_token="t",
        phone_number_id="1",
        api_version="v26.0",
        media_allowed_hosts=frozenset({"lookaside.fbsbx.com"}),
    )
    wamid = f"wamid.m2.{uuid.uuid4().hex[:8]}"
    message = {
        "id": wamid,
        "from": worker_comiteado.phone_number,
        "type": "image",
        "image": {"id": "MEDIA_M2", "mime_type": "image/jpeg", "caption": "Ya pagó"},
    }
    async with AsyncSessionLocal() as db:
        db.add(RawMessage(worker_id=worker_comiteado.id, wamid=wamid, body=message_body(message), payload=message))
        await db.commit()
    httpx_mock.add_response(
        url="https://graph.facebook.com/v26.0/MEDIA_M2",
        json={"url": "https://lookaside.fbsbx.com/m2", "mime_type": "image/jpeg", "file_size": len(JPEG)},
    )
    httpx_mock.add_response(url="https://lookaside.fbsbx.com/m2", content=JPEG)
    httpx_mock.add_response(url=UPLOAD_URL, method="PUT", json=STORED)
    httpx_mock.add_response(url=CREATE_URL, method="POST", status_code=201, json=CREATED)

    async def lookup(phone):
        return worker_comiteado

    class Settings:
        media_max_bytes = 1024
        media_max_per_hour = 20

    submitter = IntakeSubmitter(
        ticket_system=_ticket_system(), meta=meta, worker_lookup=lookup, update_log=update_media_intake
    )
    receiver = MediaReceiver(
        redis=redis_client,
        settings=Settings(),
        meta=meta,
        already_handled=media_already_handled,
        record=record_media_intake,
        on_received=submitter.submit,
    )

    await receiver.handle(worker_comiteado.phone_number, message)

    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(MediaIntake).join(RawMessage, RawMessage.id == MediaIntake.raw_message_id).where(RawMessage.wamid == wamid)
            )
        ).scalar_one()
    assert row.status == "submitted"
    assert row.intake_number == 31
    assert str(row.external_intake_id) == CREATED["id"]
    assert row.kind_hint == "desconocido"
    assert meta.sent == [submitted_text("C-31", False)]


# -- Una tanda (M3) ---------------------------------------------------------------------


def _item(n: int) -> dict:
    return {
        "log_id": str(uuid.uuid4()),
        "wamid": f"wamid.batch.{n}",
        "sha256": SHA,
        "filename": f"foto-{n}.jpg",
        "caption": None,
        "extraction": None,
        "external_user_id": USER_ID,
    }


async def test_una_tanda_crea_un_borrador_por_archivo_y_confirma_una_vez(httpx_mock):
    for n, dup in ((31, False), (32, True), (33, False)):
        httpx_mock.add_response(
            url=CREATE_URL,
            method="POST",
            status_code=201,
            json={"id": str(uuid.uuid4()), "intake_number": n, "possible_duplicate": dup},
        )
    meta = SpyMeta()
    update_log = AsyncMock()

    await _submitter(meta, update_log=update_log).create_drafts(
        "16315551181", [_item(1), _item(2), _item(3)], client_id=USER_ID, kind_hint="cobro"
    )

    assert meta.sent == [
        "Enviados a Finanzas para verificación (C-31, C-32, C-33). 1 parece repetido: ya había llegado."
    ]
    bodies = [json.loads(r.content) for r in httpx_mock.get_requests()]
    assert {b["kind_hint"] for b in bodies} == {"cobro"}
    assert {b["client_id"] for b in bodies} == {USER_ID}
    assert [c.kwargs["status"] for c in update_log.await_args_list] == ["submitted"] * 3


async def test_un_archivo_que_falla_no_detiene_a_los_demas(httpx_mock):
    httpx_mock.add_response(url=CREATE_URL, method="POST", status_code=201, json=CREATED)
    httpx_mock.add_response(
        url=CREATE_URL, method="POST", status_code=422, json={"detail": "El cliente indicado no existe"}
    )
    meta = SpyMeta()

    await _submitter(meta).create_drafts("16315551181", [_item(1), _item(2)])

    assert meta.sent == [
        "Enviado a Finanzas para verificación (C-31). No pude enviar 1 comprobante a Finanzas; "
        "mándalo otra vez o avisa a un administrador."
    ]


# -- Con la lectura del modelo (M4) -------------------------------------------------------

EXTRACTION = {
    "schema_version": 1,
    "document_type": "transferencia",
    "amount": "1234.50",
    "date": "2026-12-01",
    "concept": None,
    "reference": "EJEMPLO123",
    "counterparty": None,
    "direction_hint": None,
    "confidence": {"amount": "alta", "date": "alta"},
    "warnings": [],
    "extractor": {"provider": "anthropic", "model": "claude-haiku-5-5", "method": "vision"},
}


class FakeExtractor:
    """Como se inyecta el de DeepSeek en las pruebas de tickets."""

    def __init__(self, result=None, error: Exception | None = None):
        self.result = result
        self.error = error
        self.calls: list[str] = []

    async def extract(self, content, media_type):
        self.calls.append(media_type)
        if self.error is not None:
            raise self.error
        return self.result


async def test_la_lectura_viaja_en_el_borrador(httpx_mock):
    httpx_mock.add_response(url=UPLOAD_URL, method="PUT", json=STORED)
    httpx_mock.add_response(url=CREATE_URL, method="POST", status_code=201, json=CREATED)
    update_log = AsyncMock()
    extractor = FakeExtractor(EXTRACTION)

    await _submitter(SpyMeta(), update_log=update_log, extractor=extractor).submit(
        "16315551181", _received()
    )

    assert extractor.calls == ["image/jpeg"]
    body = json.loads(httpx_mock.get_requests()[1].content)
    assert body["extraction"] == EXTRACTION
    assert body["client_id"] is None  # la lectura nunca escoge cliente ni tipo
    assert body["kind_hint"] == "desconocido"
    assert update_log.await_args_list[0].kwargs["extraction"] == EXTRACTION


async def test_si_el_extractor_lanza_el_borrador_se_crea_sin_lectura(httpx_mock):
    httpx_mock.add_response(url=UPLOAD_URL, method="PUT", json=STORED)
    httpx_mock.add_response(url=CREATE_URL, method="POST", status_code=201, json=CREATED)
    meta = SpyMeta()

    await _submitter(meta, extractor=FakeExtractor(error=RuntimeError("se cayó"))).submit(
        "16315551181", _received()
    )

    assert json.loads(httpx_mock.get_requests()[1].content)["extraction"] is None
    assert meta.sent == [submitted_text("C-31", False)]


async def test_sin_persona_del_otro_lado_no_se_lee(httpx_mock):
    extractor = FakeExtractor(EXTRACTION)

    await _submitter(SpyMeta(), worker=_worker(external_user_id=None), extractor=extractor).submit(
        "16315551181", _received()
    )

    assert extractor.calls == []  # no se paga una lectura que no va a ningún lado
