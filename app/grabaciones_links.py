"""Links públicos que vencen al resumen de una grabación (/c/<token>): se abren sin sesión, de solo lectura.

Calcado de app/gastos_links.py: el token es base64url(sid \\n vencimiento) + "." + base64url(HMAC-SHA256 del payload).
El sid va dentro de lo firmado, así que sin la clave no se puede fabricar un link a otra grabación ni enumerarlas.
La clave sale de FOTOS_LINK_SECRET (o, si falta, de DATABASE_URL) pasada por un HMAC con un contexto propio: aunque
el secreto sea el mismo, un token de foto de ticket no verifica como token de grabación ni al revés. Cualquier falla
(adulterado, vencido, de otro contexto) devuelve None y la ruta responde siempre el mismo 404.

También firma el link corto al audio de una grabación (/api/sessions/<sid>/audio.m4a?t=<token>): un <audio> no puede
mandar el header Authorization, así que el permiso viaja en la URL. Usa otro contexto de derivación, así que un token
de /c/ no abre el audio ni al revés, y suma al payload si el audio es del modo prueba (vive en otra carpeta).
"""
import base64
import binascii
import hashlib
import hmac
import time

from . import config

SEGUNDOS_POR_DIA = 86400
CONTEXTO_DERIVACION = b"reinventar-grabacion-link-v1"
CONTEXTO_AUDIO = b"reinventar-grabacion-audio-v1"
AUDIO_TTL_S = 3 * 3600  # dura una charla larga escuchada con pausas; vencido, el reproductor pide otro
LARGO_MAXIMO_TOKEN = 200  # un token real mide ~90 caracteres: más que esto ni se intenta decodificar


def _clave(contexto: bytes = CONTEXTO_DERIVACION) -> bytes:
    base = config.FOTOS_LINK_SECRET or config.DATABASE_URL
    if not base:
        raise RuntimeError("Falta FOTOS_LINK_SECRET (y no hay DATABASE_URL para derivarlo)")
    return hmac.new(base.encode(), contexto, hashlib.sha256).digest()


def _ahora() -> int:
    return int(time.time())


def _b64(datos: bytes) -> str:
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode()


def _desb64(texto: str) -> bytes:
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def _firma(payload: bytes, contexto: bytes = CONTEXTO_DERIVACION) -> bytes:
    return hmac.new(_clave(contexto), payload, hashlib.sha256).digest()


def _token(campos: list[str], contexto: bytes) -> str:
    payload = "\n".join(campos).encode()
    return f"{_b64(payload)}.{_b64(_firma(payload, contexto))}"


def _campos(token: str, contexto: bytes) -> list[str] | None:
    """Los campos del payload si la firma es auténtica para `contexto` y no venció (el segundo campo es el
    vencimiento); None en cualquier otro caso."""
    if len(token) > LARGO_MAXIMO_TOKEN:
        return None
    try:
        cuerpo, firma = token.split(".")
        payload = _desb64(cuerpo)
        if not hmac.compare_digest(_firma(payload, contexto), _desb64(firma)):
            return None
        campos = payload.decode().split("\n")
        if len(campos) < 2 or int(campos[1]) <= _ahora():
            return None
        return campos
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None


def firmar(sid: str) -> tuple[str, int]:
    """(token, vencimiento en epoch) para la grabación sid."""
    vence = _ahora() + int(config.GRABACION_LINK_DIAS * SEGUNDOS_POR_DIA)
    return _token([sid, str(vence)], CONTEXTO_DERIVACION), vence


def verificar(token: str) -> str | None:
    """El sid si el token es auténtico y no venció; None en cualquier otro caso."""
    campos = _campos(token, CONTEXTO_DERIVACION)
    if not campos or len(campos) != 2:
        return None
    return campos[0]


def firmar_audio(sid: str, prueba: bool, ttl_s: int = AUDIO_TTL_S) -> str:
    """Token del link al audio de la grabación sid; `prueba` dice de qué carpeta sale (modo prueba o real)."""
    return _token([sid, str(_ahora() + int(ttl_s)), "1" if prueba else "0"], CONTEXTO_AUDIO)


def verificar_audio(token: str) -> tuple[str, bool] | None:
    """(sid, prueba) si el token de audio es auténtico y no venció; None en cualquier otro caso."""
    campos = _campos(token, CONTEXTO_AUDIO)
    if not campos or len(campos) != 3 or campos[2] not in ("0", "1"):
        return None
    return campos[0], campos[2] == "1"


def ruta(token: str) -> str:
    return f"/c/{token}"
