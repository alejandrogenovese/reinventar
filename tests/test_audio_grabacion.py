"""Escuchar la grabación: link firmado al audio (/api/sessions/<sid>/audio/link) y el m4a que se sirve sin Bearer, con
Range para saltar. Corre en CI: Postgres local y ffmpeg, sin APIs."""
import shutil
import subprocess
import uuid

import pytest
from fastapi.testclient import TestClient

from app import audio, config, db, grabaciones_links, sandbox
from app.main import app
from tests.conftest import TEST_ADMIN, TEST_ADMIN_PASSWORD, login_headers

PASSWORD = "audiopass1234"
SEGUNDOS = "2"


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", SEGUNDOS,
                    *args], check=True, capture_output=True)


def _ogg(sid: str, prueba: bool = False):
    """work/full.ogg como lo deja el pipeline antes de terminar (opus 16 kHz mono)."""
    work = audio.dir_de(sid, prueba) / "work"
    work.mkdir(parents=True, exist_ok=True)
    _ffmpeg("-c:a", "libopus", "-b:a", "24k", str(work / "full.ogg"))


def _pedazo(sid: str):
    """Un pedazo de chunks/ como los que sube la PWA (webm/opus): lo único que queda cuando la grabación ya está lista."""
    destino = audio.dir_de(sid, False) / "chunks" / "000" / "000000.webm"
    destino.parent.mkdir(parents=True, exist_ok=True)
    _ffmpeg("-c:a", "libopus", "-f", "webm", str(destino))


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


# --- el link ----------------------------------------------------------------------------------------------

def test_el_link_requiere_sesion_iniciada(cli):
    sid = _grabacion(cli)
    _ogg(sid)
    assert _link(cli, sid, headers={}).status_code == 401


def test_sin_audio_el_link_es_404_y_no_tiene_audio(cli):
    sid = _grabacion(cli)
    assert _link(cli, sid).status_code == 404
    assert cli.get(f"/api/sessions/{sid}", headers=cli.user).json()["tiene_audio"] is False


def test_sin_terminar_el_link_es_404(cli):
    sid = _grabacion(cli, listo=False)
    _ogg(sid)
    assert _link(cli, sid).status_code == 404
    assert cli.get(f"/api/sessions/{sid}", headers=cli.user).json()["tiene_audio"] is False


def test_con_la_llave_apagada_no_hay_audio(cli, monkeypatch):
    sid = _grabacion(cli)
    _ogg(sid)
    token = grabaciones_links.firmar_audio(sid, False)
    monkeypatch.setattr(config, "AUDIO_REPRODUCTOR", False)
    assert _link(cli, sid).status_code == 404
    assert cli.get(f"/api/sessions/{sid}/audio.m4a?t={token}").status_code == 404
    assert cli.get(f"/api/sessions/{sid}", headers=cli.user).json()["tiene_audio"] is False


def test_lista_y_con_audio_tiene_audio(cli):
    sid = _grabacion(cli)
    _ogg(sid)
    assert cli.get(f"/api/sessions/{sid}", headers=cli.user).json()["tiene_audio"] is True


# --- el audio ---------------------------------------------------------------------------------------------

def test_el_link_sirve_m4a_sin_bearer_y_responde_range(cli):
    sid = _grabacion(cli)
    _ogg(sid)
    url = _link(cli, sid).json()["url"]
    assert url.startswith(f"/api/sessions/{sid}/audio.m4a?t=")

    r = cli.get(url)  # sin headers: como el <audio> del navegador
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/mp4"
    assert r.headers["cache-control"] == "private, max-age=600"
    assert "content-encoding" not in r.headers  # GzipSelectivo no comprime .m4a
    assert r.content[4:8] == b"ftyp"  # contenedor MP4

    parcial = cli.get(url, headers={"Range": "bytes=0-99"})
    assert parcial.status_code == 206
    assert parcial.headers["content-range"].startswith("bytes 0-99/")
    assert len(parcial.content) == 100


def test_ya_lista_arma_el_audio_desde_los_pedazos(cli):
    # El pipeline borra work/ (con full.ogg) al terminar: quedan solo los pedazos que subió la PWA.
    sid = _grabacion(cli)
    _pedazo(sid)
    assert cli.get(f"/api/sessions/{sid}", headers=cli.user).json()["tiene_audio"] is True
    r = cli.get(_link(cli, sid).json()["url"])
    assert r.status_code == 200 and r.content[4:8] == b"ftyp"
    assert not (audio.dir_de(sid, False) / audio.ESCUCHA_TRABAJO).exists()  # no deja temporales


def test_el_m4a_se_arma_una_sola_vez(cli, monkeypatch):
    sid = _grabacion(cli)
    _ogg(sid)
    url = _link(cli, sid).json()["url"]
    monkeypatch.setattr(audio, "_a_m4a", lambda *_: pytest.fail("volvió a transcodificar"))
    assert cli.get(url).status_code == 200


@pytest.mark.parametrize("caso", ["vencido", "de otra grabacion", "del link publico", "adulterado", "vacio"])
def test_un_token_que_no_corresponde_es_404(cli, caso):
    sid = _grabacion(cli)
    _ogg(sid)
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


# --- modo prueba ------------------------------------------------------------------------------------------

def test_en_modo_prueba_sirve_el_audio_de_la_carpeta_de_prueba(cli):
    assert cli.put(f"/api/admin/users/{cli.nombre}/sandbox", headers=cli.admin, json={"active": True}).status_code == 200
    try:
        sid = cli.post("/api/sessions", headers=cli.user, json={"title": "Prueba", "kind": "Breakout"}).json()["id"]
        cli.creadas.append(sid)
        with sandbox.activar(sandbox.Sandbox(username=cli.nombre)):
            db.update_session(sid, status="ready")
        _ogg(sid, prueba=True)

        assert cli.get(f"/api/sessions/{sid}", headers=cli.user).json()["tiene_audio"] is True
        url = _link(cli, sid).json()["url"]
        assert cli.get(url).status_code == 200
        assert (audio.dir_de(sid, True) / audio.ESCUCHA_M4A).exists()
        assert not audio.dir_de(sid, False).exists()
        # Un token del modo real para la misma grabación no encuentra audio en la carpeta real.
        assert cli.get(f"/api/sessions/{sid}/audio.m4a?t={grabaciones_links.firmar_audio(sid, False)}").status_code == 404
    finally:
        cli.put(f"/api/admin/users/{cli.nombre}/sandbox", headers=cli.admin, json={"active": False})
        with sandbox.activar(sandbox.Sandbox(username=cli.nombre)):
            for sid in cli.creadas:
                db.delete_session(sid)
