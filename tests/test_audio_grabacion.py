"""Escuchar la grabación: link firmado al audio (/api/sessions/<sid>/audio/link), que arma el m4a en segundo plano
(202 mientras tanto), y el m4a que se sirve sin Bearer, con Range para saltar. Corre en CI: Postgres local y ffmpeg,
sin APIs."""
import logging
import shutil
import subprocess
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app import audio, config, db, grabaciones_links, limites, pipeline, sandbox
from app.main import SinTokenDeAudio, app
from tests.conftest import TEST_ADMIN, TEST_ADMIN_PASSWORD, login_headers

PASSWORD = "audiopass1234"
SEGUNDOS = "2"
ESPERA_MAXIMA_S = 30


def _pedazo(sid: str, prueba: bool = False):
    """Un pedazo de chunks/ como los que sube la PWA (webm/opus): de ahí sale siempre el audio para escuchar."""
    destino = audio.dir_de(sid, prueba) / "chunks" / "000" / "000000.webm"
    destino.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", SEGUNDOS,
                    "-c:a", "libopus", "-f", "webm", str(destino)], check=True, capture_output=True)


def _esperar_transcodificaciones():
    limite = time.monotonic() + ESPERA_MAXIMA_S
    while audio._en_curso:
        assert time.monotonic() < limite, "la transcodificación no terminó"
        time.sleep(0.05)


@pytest.fixture
def cli():
    with TestClient(app) as c:
        c.admin = login_headers(c, TEST_ADMIN, TEST_ADMIN_PASSWORD)
        c.nombre = f"audio_{uuid.uuid4().hex[:6]}"
        assert c.post("/api/admin/users", headers=c.admin,
                      json={"username": c.nombre, "password": PASSWORD}).status_code == 200
        c.user = login_headers(c, c.nombre, PASSWORD)
        c.creadas = []
        yield c
        _esperar_transcodificaciones()
        for sid in c.creadas:
            db.delete_session(sid)
            for prueba in (False, True):
                shutil.rmtree(audio.dir_de(sid, prueba), ignore_errors=True)


def _grabacion(c, listo=True):
    sid = db.create_session("Audio de prueba", "Breakout", f"A{uuid.uuid4().hex[:6].upper()}", created_by=c.nombre)["id"]
    if listo:
        db.update_session(sid, status="ready")
    c.creadas.append(sid)
    return sid


def _link(c, sid, headers=None):
    return c.get(f"/api/sessions/{sid}/audio/link", headers=c.user if headers is None else headers)


def _url_lista(c, sid, headers=None) -> str:
    """Pide el link como la PWA: 202 mientras se arma, hasta el 200 con la URL."""
    primero = _link(c, sid, headers)
    assert primero.status_code in (200, 202), primero.text
    _esperar_transcodificaciones()
    r = _link(c, sid, headers)
    assert r.status_code == 200, r.text
    return r.json()["url"]


# --- el link ----------------------------------------------------------------------------------------------

def test_el_link_requiere_sesion_iniciada(cli):
    sid = _grabacion(cli)
    _pedazo(sid)
    assert _link(cli, sid, headers={}).status_code == 401


def test_sin_audio_el_link_es_404_y_no_tiene_audio(cli):
    sid = _grabacion(cli)
    assert _link(cli, sid).status_code == 404
    assert cli.get(f"/api/sessions/{sid}", headers=cli.user).json()["tiene_audio"] is False


def test_sin_terminar_el_link_es_404_aunque_haya_m4a(cli):
    sid = _grabacion(cli)
    _pedazo(sid)
    _url_lista(cli, sid)
    db.update_session(sid, status="translating")
    assert _link(cli, sid).status_code == 404
    assert cli.get(f"/api/sessions/{sid}", headers=cli.user).json()["tiene_audio"] is False


def test_con_la_llave_apagada_no_hay_audio(cli, monkeypatch):
    sid = _grabacion(cli)
    _pedazo(sid)
    url = _url_lista(cli, sid)
    monkeypatch.setattr(config, "AUDIO_REPRODUCTOR", False)
    assert _link(cli, sid).status_code == 404
    assert cli.get(url).status_code == 404
    assert cli.get(f"/api/sessions/{sid}", headers=cli.user).json()["tiene_audio"] is False


def test_lista_y_con_pedazos_tiene_audio(cli):
    sid = _grabacion(cli)
    _pedazo(sid)
    assert cli.get(f"/api/sessions/{sid}", headers=cli.user).json()["tiene_audio"] is True


def test_el_link_da_202_mientras_se_arma_y_despues_200(cli):
    sid = _grabacion(cli)
    _pedazo(sid)
    r = _link(cli, sid)
    assert r.status_code == 202 and r.json() == {"preparando": True}
    _esperar_transcodificaciones()
    listo = _link(cli, sid)
    assert listo.status_code == 200
    assert listo.json()["url"].startswith(f"/api/sessions/{sid}/audio.m4a?t=")
    assert not (audio.dir_de(sid, False) / audio.ESCUCHA_TRABAJO).exists()  # no deja temporales
    assert not (audio.dir_de(sid, False) / f"{audio.ESCUCHA_M4A}.tmp").exists()


def test_el_m4a_se_arma_una_sola_vez(cli, monkeypatch):
    sid = _grabacion(cli)
    _pedazo(sid)
    url = _url_lista(cli, sid)
    monkeypatch.setattr(audio, "_a_m4a", lambda *_: pytest.fail("volvió a transcodificar"))
    assert _link(cli, sid).status_code == 200
    assert cli.get(url).status_code == 200


def test_si_ffmpeg_falla_lo_informa_una_vez_y_despues_reintenta(cli, monkeypatch):
    sid = _grabacion(cli)
    _pedazo(sid)

    def falla(_src, tmp):
        tmp.write_bytes(b"a medias")
        raise RuntimeError("ffmpeg falló")

    monkeypatch.setattr(audio, "_a_m4a", falla)
    assert _link(cli, sid).status_code == 202
    _esperar_transcodificaciones()
    assert not (audio.dir_de(sid, False) / f"{audio.ESCUCHA_M4A}.tmp").exists()  # el .tmp a medias se borra
    assert _link(cli, sid).status_code == 404
    assert _link(cli, sid).status_code == 202


def test_un_reintento_durante_la_transcodificacion_no_revive_el_audio_viejo(cli, monkeypatch):
    sid = _grabacion(cli)
    _pedazo(sid)
    original = audio._a_m4a

    def con_reintento_en_el_medio(src, tmp):
        original(src, tmp)
        audio.olvidar_m4a(sid)  # lo que hace «Reintentar» mientras ffmpeg todavía corre

    monkeypatch.setattr(audio, "_a_m4a", con_reintento_en_el_medio)
    assert _link(cli, sid).status_code == 202
    _esperar_transcodificaciones()
    assert audio.m4a_listo(sid, False) is None


def test_reintentar_borra_el_m4a(cli, monkeypatch):
    monkeypatch.setattr(pipeline, "enqueue", lambda sid: None)
    sid = _grabacion(cli)
    _pedazo(sid)
    url = _url_lista(cli, sid)
    assert cli.post(f"/api/sessions/{sid}/retry", headers=cli.user).status_code == 200
    assert cli.get(url).status_code == 404


def test_el_link_tiene_cupo_por_usuario(cli, monkeypatch):
    monkeypatch.setattr(limites, "links_audio", limites.Limite(2, limites.VENTANA_LINKS_AUDIO))
    sid = _grabacion(cli)
    assert _link(cli, sid).status_code == 404
    assert _link(cli, sid).status_code == 404
    assert _link(cli, sid).status_code == 429


# --- el audio ---------------------------------------------------------------------------------------------

def test_el_link_sirve_m4a_sin_bearer_y_responde_range(cli):
    sid = _grabacion(cli)
    _pedazo(sid)
    url = _url_lista(cli, sid)

    r = cli.get(url)  # sin headers: como el <audio> del navegador
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/mp4"
    assert r.headers["cache-control"] == "private, max-age=60"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert "content-encoding" not in r.headers  # GzipSelectivo no comprime .m4a
    assert r.content[4:8] == b"ftyp"  # contenedor MP4

    parcial = cli.get(url, headers={"Range": "bytes=0-99"})
    assert parcial.status_code == 206
    assert parcial.headers["content-range"].startswith("bytes 0-99/")
    assert len(parcial.content) == 100


def test_sin_m4a_armado_el_audio_es_404_sin_llamar_a_ffmpeg(cli, monkeypatch):
    sid = _grabacion(cli)
    _pedazo(sid)
    monkeypatch.setattr(audio, "_run", lambda *_: pytest.fail("llamó a ffmpeg"))
    assert cli.get(f"/api/sessions/{sid}/audio.m4a?t={grabaciones_links.firmar_audio(sid, False)}").status_code == 404


@pytest.mark.parametrize("caso", ["vencido", "de otra grabacion", "del link publico", "adulterado", "vacio"])
def test_un_token_que_no_corresponde_es_404(cli, caso):
    sid = _grabacion(cli)
    _pedazo(sid)
    _url_lista(cli, sid)
    otra = _grabacion(cli)
    token = {
        "vencido": grabaciones_links.firmar_audio(sid, False, ttl_s=-1),
        "de otra grabacion": grabaciones_links.firmar_audio(otra, False),
        "del link publico": grabaciones_links.firmar(sid)[0],
        "adulterado": grabaciones_links.firmar_audio(sid, False)[:-3] + "AAA",
        "vacio": "",
    }[caso]
    r = cli.get(f"/api/sessions/{sid}/audio.m4a?t={token}")
    assert r.status_code == 404
    assert r.json()["detail"] == "Audio no disponible"


def test_los_tokens_de_audio_y_de_link_publico_no_se_cruzan(cli):
    sid = _grabacion(cli)
    assert grabaciones_links.verificar(grabaciones_links.firmar_audio(sid, False)) is None
    assert grabaciones_links.verificar_audio(grabaciones_links.firmar(sid)[0]) is None
    assert grabaciones_links.verificar_audio(grabaciones_links.firmar_audio(sid, True)) == (sid, True)
    assert grabaciones_links.verificar(grabaciones_links.firmar(sid)[0]) == sid


def test_el_log_de_accesos_no_muestra_el_token():
    registro = logging.LogRecord("uvicorn.access", 20, "", 0, '%s - "%s %s HTTP/%s" %d',
                                               ("1.2.3.4", "GET", "/api/sessions/x/audio.m4a?t=SECRETO.FIRMA&y=1", "1.1", 200), None)
    SinTokenDeAudio().filter(registro)
    assert "SECRETO" not in registro.getMessage() and "t=***&y=1" in registro.getMessage()


# --- modo prueba ------------------------------------------------------------------------------------------

def test_en_modo_prueba_sirve_el_audio_de_la_carpeta_de_prueba(cli):
    assert cli.put(f"/api/admin/users/{cli.nombre}/sandbox", headers=cli.admin, json={"active": True}).status_code == 200
    try:
        sid = cli.post("/api/sessions", headers=cli.user, json={"title": "Prueba", "kind": "Breakout"}).json()["id"]
        cli.creadas.append(sid)
        with sandbox.activar(sandbox.Sandbox(username=cli.nombre)):
            db.update_session(sid, status="ready")
        _pedazo(sid, prueba=True)

        assert cli.get(f"/api/sessions/{sid}", headers=cli.user).json()["tiene_audio"] is True
        url = _url_lista(cli, sid)  # sigue_valido() consulta el schema de prueba desde el hilo de fondo
        assert cli.get(url).status_code == 200
        assert audio.m4a_listo(sid, True) is not None
        assert audio.m4a_listo(sid, False) is None
        # Un token del modo real para la misma grabación no encuentra audio en la carpeta real.
        assert cli.get(f"/api/sessions/{sid}/audio.m4a?t={grabaciones_links.firmar_audio(sid, False)}").status_code == 404
    finally:
        cli.put(f"/api/admin/users/{cli.nombre}/sandbox", headers=cli.admin, json={"active": False})
        with sandbox.activar(sandbox.Sandbox(username=cli.nombre)):
            for sid in cli.creadas:
                db.delete_session(sid)
