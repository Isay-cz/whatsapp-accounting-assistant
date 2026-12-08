"""
Archivos de Meta (orden M1): datos del archivo, descarga con tope y la lista de
hosts a los que se les manda el token.
"""

import base64
import hashlib

import pytest

from services.meta.client import MediaError, MetaClient, sha256_matches

API_VERSION = "v26.0"
MEDIA_URL = "https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=123"
CONTENT = b"\x89PNG\r\n\x1a\n" + b"comprobante"


def _client() -> MetaClient:
    return MetaClient(
        access_token="test-token",
        phone_number_id="123456123",
        api_version=API_VERSION,
        media_allowed_hosts=frozenset({"lookaside.fbsbx.com"}),
    )


async def test_get_media_info_regresa_la_url_y_sus_datos(httpx_mock):
    httpx_mock.add_response(
        url=f"https://graph.facebook.com/{API_VERSION}/media-1",
        json={
            "messaging_product": "whatsapp",
            "url": MEDIA_URL,
            "mime_type": "image/png",
            "sha256": hashlib.sha256(CONTENT).hexdigest(),
            "file_size": "19",
            "id": "media-1",
        },
    )

    info = await _client().get_media_info("media-1")

    assert info.url == MEDIA_URL
    assert info.mime_type == "image/png"
    assert info.file_size == 19
    assert httpx_mock.get_requests()[0].headers["Authorization"] == "Bearer test-token"


async def test_get_media_info_sin_url_es_error(httpx_mock):
    httpx_mock.add_response(json={"error": {"message": "no"}})
    with pytest.raises(MediaError) as err:
        await _client().get_media_info("media-1")
    assert err.value.reason == "bad_response"


async def test_descarga_manda_el_token_y_compara_el_sha(httpx_mock):
    httpx_mock.add_response(url=MEDIA_URL, content=CONTENT)

    content = await _client().download_media(
        MEDIA_URL, max_bytes=1024, expected_sha256=hashlib.sha256(CONTENT).hexdigest()
    )

    assert content == CONTENT
    assert httpx_mock.get_requests()[0].headers["Authorization"] == "Bearer test-token"


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example.com/archivo",
        "http://lookaside.fbsbx.com/archivo",  # sin TLS el token viajaría en claro
        "https://lookaside.fbsbx.com.evil.example.com/archivo",
        "http://graph.facebook.com/archivo",  # el origen de Graph es https
        "https:///archivo",
    ],
)
async def test_un_host_fuera_de_la_lista_no_recibe_el_token(httpx_mock, url):
    with pytest.raises(MediaError) as err:
        await _client().download_media(url, max_bytes=1024)
    assert err.value.reason == "host_not_allowed"
    assert httpx_mock.get_requests() == []


async def test_el_mismo_origen_que_graph_recibe_el_token(httpx_mock):
    """El receptor de prueba (M5) sirve el archivo en su propio `http`: es donde
    ya va el token de cada llamada, así que no se le da a nadie nuevo."""
    client = MetaClient(
        access_token="test-token",
        phone_number_id="123456123",
        api_version=API_VERSION,
        base_url="http://bot-meta-sink:8099",
        media_allowed_hosts=frozenset({"lookaside.fbsbx.com"}),
    )
    url = "http://bot-meta-sink:8099/_media/smoke-1"
    httpx_mock.add_response(url=url, content=CONTENT)

    assert await client.download_media(url, max_bytes=1024) == CONTENT
    for other in (
        "http://bot-meta-sink:9999/_media/smoke-1",  # otro puerto
        "https://bot-meta-sink:8099/_media/smoke-1",  # otro esquema
        "http://evil.example.com/_media/smoke-1",
    ):
        assert not client.media_host_allowed(other)


async def test_un_archivo_mas_grande_que_el_tope_se_corta(httpx_mock):
    httpx_mock.add_response(url=MEDIA_URL, content=b"x" * 5000)
    with pytest.raises(MediaError) as err:
        await _client().download_media(MEDIA_URL, max_bytes=1000)
    assert err.value.reason == "too_large"


async def test_un_sha_distinto_es_error(httpx_mock):
    httpx_mock.add_response(url=MEDIA_URL, content=CONTENT)
    with pytest.raises(MediaError) as err:
        await _client().download_media(MEDIA_URL, max_bytes=1024, expected_sha256="0" * 64)
    assert err.value.reason == "sha_mismatch"


def test_el_sha_de_meta_se_acepta_en_hexadecimal_o_base64():
    digest = hashlib.sha256(CONTENT).digest()
    assert sha256_matches(digest.hex(), digest)
    assert sha256_matches(digest.hex().upper(), digest)
    assert sha256_matches(base64.b64encode(digest).decode(), digest)
    assert sha256_matches(None, digest)
    assert not sha256_matches("abc", digest)
