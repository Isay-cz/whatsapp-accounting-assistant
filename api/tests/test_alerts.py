"""Canal de alertas de Meta (CLAUDE.md, decisión #22)."""

import logging

import httpx

from config import get_settings
from services.alerts import (
    HealthchecksAlertNotifier,
    LoggingAlertNotifier,
    get_alert_notifier,
)

CHECK_URL = "https://hc-ping.test/11111111-2222-3333-4444-555555555555"


def _settings(url: str):
    return get_settings().model_copy(update={"alerts_healthcheck_url": url})


def test_sin_url_las_alertas_van_solo_al_log():
    assert isinstance(get_alert_notifier(_settings("")), LoggingAlertNotifier)
    assert isinstance(get_alert_notifier(_settings("   ")), LoggingAlertNotifier)


def test_con_url_se_usa_healthchecks():
    assert isinstance(get_alert_notifier(_settings(CHECK_URL)), HealthchecksAlertNotifier)


async def test_manda_la_alerta_a_fail_con_el_aviso_en_el_cuerpo(httpx_mock):
    httpx_mock.add_response(url=CHECK_URL, text="OK")
    httpx_mock.add_response(url=f"{CHECK_URL}/fail", text="OK")

    # Con diagonal final en la URL configurada: no debe duplicarse.
    await HealthchecksAlertNotifier(CHECK_URL + "/").notify("account_update", "event=DISABLED")

    request = httpx_mock.get_requests()[-1]
    assert request.method == "POST"
    assert str(request.url) == f"{CHECK_URL}/fail"
    assert request.content.decode() == "[account_update] event=DISABLED"


async def test_cada_alerta_reinicia_el_check_antes_del_fail(httpx_mock):
    # healthchecks.io solo avisa al pasar de verde a rojo: sin el ping de éxito,
    # la segunda alerta encontraría el check ya en rojo y no avisaría.
    httpx_mock.add_response(url=CHECK_URL, text="OK")
    httpx_mock.add_response(url=f"{CHECK_URL}/fail", text="OK")
    notifier = HealthchecksAlertNotifier(CHECK_URL)

    await notifier.notify("account_update", "event=DISABLED")
    await notifier.notify("security", "event=X")

    urls = [str(r.url) for r in httpx_mock.get_requests()]
    assert urls == [CHECK_URL, f"{CHECK_URL}/fail", CHECK_URL, f"{CHECK_URL}/fail"]
    # El ping de éxito va sin cuerpo: el aviso queda solo en el `/fail`.
    assert httpx_mock.get_requests()[0].content == b""


async def test_si_el_reinicio_falla_la_alerta_sale_igual(httpx_mock, caplog):
    httpx_mock.add_response(url=CHECK_URL, status_code=500)
    httpx_mock.add_response(url=f"{CHECK_URL}/fail", text="OK")

    with caplog.at_level(logging.WARNING, logger="bot.alerts"):
        await HealthchecksAlertNotifier(CHECK_URL).notify("security", "event=X")

    assert str(httpx_mock.get_requests()[-1].url) == f"{CHECK_URL}/fail"
    assert "No se pudo reiniciar el check" in caplog.text
    assert "No se pudo mandar la alerta" not in caplog.text
    assert CHECK_URL not in caplog.text


async def test_si_el_reinicio_no_llega_la_alerta_sale_igual(httpx_mock):
    httpx_mock.add_exception(httpx.ConnectTimeout("lento"), url=CHECK_URL)
    httpx_mock.add_response(url=f"{CHECK_URL}/fail", text="OK")

    await HealthchecksAlertNotifier(CHECK_URL).notify("security", "event=X")

    assert str(httpx_mock.get_requests()[-1].url) == f"{CHECK_URL}/fail"


async def test_un_error_de_healthchecks_no_se_propaga(httpx_mock, caplog):
    httpx_mock.add_response(url=CHECK_URL, status_code=500)
    httpx_mock.add_response(url=f"{CHECK_URL}/fail", status_code=500)

    with caplog.at_level(logging.WARNING, logger="bot.alerts"):
        await HealthchecksAlertNotifier(CHECK_URL).notify("security", "event=X")

    # La alerta queda en el log aunque no haya llegado…
    assert "ALERTA [security]: event=X" in caplog.text
    assert "No se pudo mandar la alerta" in caplog.text
    # …pero no la URL del check, que funciona como su credencial.
    assert CHECK_URL not in caplog.text


async def test_healthchecks_inalcanzable_no_se_propaga(httpx_mock):
    httpx_mock.add_exception(httpx.ConnectError("sin red"), url=CHECK_URL)
    httpx_mock.add_exception(httpx.ConnectError("sin red"), url=f"{CHECK_URL}/fail")

    await HealthchecksAlertNotifier(CHECK_URL).notify("security", "event=X")


async def test_el_cuerpo_se_acota(httpx_mock):
    httpx_mock.add_response(url=CHECK_URL, text="OK")
    httpx_mock.add_response(url=f"{CHECK_URL}/fail", text="OK")

    await HealthchecksAlertNotifier(CHECK_URL).notify("security", "x" * 10_000)

    assert len(httpx_mock.get_requests()[-1].content) == 2000
