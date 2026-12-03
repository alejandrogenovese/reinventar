"""API de ReinventAR + hosting de la PWA."""
import asyncio
import itertools
import json
import logging
import os
import re
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import PurePosixPath
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import (
    __version__,
    actividades_api,
    admin_api,
    audio,
    auth_api,
    cabeceras,
    catalog,
    charlas_auto,
    charlas_nuevas_api,
    clima_api,
    codigos_api,
    comer_api,
    config,
    conversor_api,
    cotizacion,
    cuerpo,
    db,
    demos_api,
    documentos_api,
    estado_api,
    eventos_auto,
    eventos_excel_api,
    events,
    events_api,
    ficha_api,
    fragmentos,
    gastos_api,
    grabaciones_api,
    grabaciones_links,
    grupo_api,
    guided_api,
    huecos,
    interview_api,
    itinerary_api,
    knowledge_api,
    limites,
    lleno_api,
    mail_api,
    my_events_api,
    novedades_api,
    numeros_api,
    ofertas_api,
    passkey_api,
    pendientes_api,
    personas_api,
    pg,
    pipeline,
    push,
    push_api,
    salud,
    sandbox,
    search,
    shows,
    shows_api,
    talks,
    ubicacion_api,
    viajes_api,
    viajes_pendientes,
    vigia,
    voto_resumen_api,
)
from .auth import auth, bearer, context_for_token
from .canonical_host import WwwRedirectMiddleware
from .esquema_proxy import EsquemaProxyMiddleware
from .llm_router import como_usuario

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class SinTokenDeAudio(logging.Filter):
    """En el log de accesos de uvicorn, tapa el token de los links al audio (…/audio.m4a?t=…): es una credencial."""

    _TOKEN = re.compile(r"([?&]t=)[^&\s]+")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(self._TOKEN.sub(r"\1***", a) if isinstance(a, str) and "t=" in a else a
                                for a in record.args)
        return True


logging.getLogger("uvicorn.access").addFilter(SinTokenDeAudio())


@asynccontextmanager
async def lifespan(_app):
    db.init()
    viajes_pendientes.sembrar_a_quienes_tienen_lista()  # los sugeridos nuevos, a quien ya tiene lista
    if not config.BOOTSTRAP_USERS:
        logging.warning("BOOTSTRAP_USERS vacío: nadie va a poder loguearse hasta que lo configures")
    try:
        catalog.load()
        events.load()
        shows.load()
        search.warm_async()  # embeddings en segundo plano: mientras tanto se busca solo por palabras
    except catalog.CatalogUnavailable as e:
        # No tumbamos la grabación por esto: el itinerario queda sin catálogo hasta que se resuelva.
        logging.warning("No se pudo cargar el catálogo de re:Invent (%s): /api/catalog y /api/itinerary van a fallar", e)
    fragmentos.indexar_pendientes_async()  # grabaciones viejas o sin indexar: en segundo plano
    pipeline.start_worker()
    push.start_worker()
    eventos_auto.start_worker()
    charlas_auto.start_worker()
    cotizacion.start_worker()
    vigia.start_worker()  # después de pipeline y push: los mira a ellos
    gastos_api.al_arrancar()
    documentos_api.al_arrancar()
    yield
    pg.close()


class SandboxMiddleware:
    """Si el pedido es de un usuario en modo prueba, lo corre dentro de su sandbox (ver app/sandbox.py), y deja el
    usuario a mano para las trazas del LLM (app/llm_router.py: gasto y trazas por persona).
    ASGI puro, no BaseHTTPMiddleware: así las contextvars llegan al endpoint y al threadpool de los endpoints sync."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        token = bearer(headers.get(b"authorization", b"").decode("latin-1"))
        username, sb = await run_in_threadpool(context_for_token, token, scope) if token else (None, None)
        with sandbox.activar(sb), como_usuario(username):
            return await self.app(scope, receive, send)


GZIP_TAMANO_MINIMO = 1000  # bytes: por debajo, comprimir cuesta más CPU de lo que ahorra
# Ya vienen comprimidos (imágenes, audio, tipografías, zip): gzip no les saca nada y gasta CPU.
EXTENSIONES_COMPRIMIDAS = frozenset({
    ".png", ".jpg", ".jpeg", ".webp", ".avif", ".gif", ".ico", ".woff", ".woff2",
    ".mp3", ".m4a", ".ogg", ".opus", ".webm", ".mp4", ".zip", ".gz",
})


class GzipSelectivo:
    """GZipMiddleware de Starlette, salvo en lo que no se comprime: archivos ya comprimidos (por extensión) y pedidos
    con Range (un 206 gzipeado no sirve para reanudar). Respuestas con Content-Encoding propio las deja pasar la
    propia GZipMiddleware. ASGI puro, como los otros middlewares."""

    def __init__(self, app, minimum_size: int = GZIP_TAMANO_MINIMO):
        self.app = app
        self._gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and self._no_comprimir(scope):
            return await self.app(scope, receive, send)
        return await self._gzip(scope, receive, send)

    @staticmethod
    def _no_comprimir(scope) -> bool:
        if any(nombre == b"range" for nombre, _ in scope.get("headers") or []):
            return True
        return PurePosixPath(scope["path"]).suffix.lower() in EXTENSIONES_COMPRIMIDAS


app = FastAPI(title="ReinventAR", version=__version__, lifespan=lifespan)
app.add_middleware(SandboxMiddleware)
app.add_middleware(cabeceras.CabecerasMiddleware)
app.add_middleware(GzipSelectivo)  # por fuera de las cabeceras (que no tocan el cuerpo) y por dentro del redirect
app.add_middleware(WwwRedirectMiddleware)  # el último que se agrega corre primero: www. redirige antes que nada
app.add_middleware(EsquemaProxyMiddleware)  # el más externo: fija https antes de los redirects de rutas y StaticFiles
app.include_router(auth_api.router)
app.include_router(mail_api.router)
app.include_router(admin_api.router)
app.include_router(passkey_api.router)
app.include_router(knowledge_api.router)
app.include_router(itinerary_api.router)
app.include_router(interview_api.router)
app.include_router(guided_api.router)
app.include_router(my_events_api.router)
app.include_router(eventos_excel_api.router)
app.include_router(events_api.router)
app.include_router(shows_api.router)
app.include_router(push_api.router)
app.include_router(ofertas_api.router)
app.include_router(pendientes_api.router)
app.include_router(viajes_api.router)
app.include_router(ubicacion_api.router)
app.include_router(numeros_api.router)
app.include_router(lleno_api.router)
app.include_router(voto_resumen_api.router)
app.include_router(gastos_api.router)
app.include_router(gastos_api.router_publico)
app.include_router(documentos_api.router)
app.include_router(grabaciones_api.router)  # antes de /api/sessions/{sid}: /api/sessions/activa
app.include_router(huecos.router)
app.include_router(codigos_api.router)
app.include_router(demos_api.router)
app.include_router(comer_api.router)
app.include_router(actividades_api.router)
app.include_router(conversor_api.router)
app.include_router(clima_api.router)
app.include_router(estado_api.router)
app.include_router(ficha_api.router)
app.include_router(novedades_api.router)
app.include_router(charlas_nuevas_api.router)
app.include_router(personas_api.router)
app.include_router(grupo_api.router)


@app.exception_handler(RequestValidationError)
async def validacion(_request: Request, exc: RequestValidationError):
    """El 422 estándar, sin devolver lo que mandó el cliente (input) ni el contexto: un NaN o un Infinity en el body
    no se puede escribir como JSON y el pedido terminaba en un 500 en vez de un 422."""
    errores = [{k: v for k, v in e.items() if k not in ("input", "ctx")} for e in exc.errors()]
    return JSONResponse({"detail": errores}, status_code=422)


@app.exception_handler(catalog.CatalogUnavailable)
async def _catalog_unavailable(_request, exc: catalog.CatalogUnavailable):
    logging.error("Catálogo de re:Invent no disponible: %s", exc)
    return JSONResponse({"detail": "El catálogo de sesiones no está disponible en el servidor todavía."}, status_code=503)


def _session_or_404(sid: str):
    s = db.get_session(sid)
    if not s:
        raise HTTPException(404, "Sesión inexistente")
    return s


class NewSession(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    kind: str
    code: str | None = Field(None, max_length=40)
    venue: str | None = Field(None, max_length=120)
    speaker: str | None = Field(None, max_length=200)
    # Grabar sin señal: el cliente manda el id de su sesión local y la hora real; con el mismo client_id, reintentar el
    # alta devuelve la misma sesión.
    client_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{6,64}$")
    recorded_at: AwareDatetime | None = None  # ISO 8601 con zona horaria (por ejemplo, 2026-12-01T14:05:00Z)


RECORDED_AT_FUTURO_MAX_S = 5 * 60  # tolerancia por desfase entre el reloj del celular y el del servidor
RECORDED_AT_PASADO_MAX_S = 2 * 24 * 3600


def _hora_de_grabacion(recorded_at: AwareDatetime | None) -> float | None:
    """La hora real de la grabación como epoch, o 422 si es del futuro o de hace más de dos días."""
    if recorded_at is None:
        return None
    hora = recorded_at.timestamp()
    desfase = time.time() - hora
    if desfase < -RECORDED_AT_FUTURO_MAX_S:
        raise HTTPException(422, "recorded_at no puede ser del futuro")
    if desfase > RECORDED_AT_PASADO_MAX_S:
        raise HTTPException(422, "recorded_at es de hace más de 2 días")
    return hora


# Topes de una grabación: parte = tramo entre pausas o cambios de micrófono; pedazo = 10 s de audio
# (TIMESLICE_MS en web/js/recorder.js), así que 100.000 pedazos son más de 270 horas.
MAX_PARTES = 1000
MAX_PEDAZOS = 100_000
MAX_PARTES_POR_GRABACION = 200
OTRA_CUENTA = "otra_cuenta"  # código estable (como must_change_password): la PWA lo compara para marcar el pedazo
GRABACION_DEMASIADO_GRANDE = "La grabación llegó al tope de audio que se puede subir: terminala y empezá otra."
GRABACIONES_DEL_DIA = (f"Llegaste al tope de {limites.GRABACIONES_NUEVAS_POR_DIA} grabaciones nuevas en 24 horas. "
                       "Si necesitás más, avisale a un admin.")
YA_SE_PROCESA = "La grabación ya se está procesando: esperá a que termine antes de reintentar."
MAX_FALTANTES_INFORMADOS = 1000  # por parte: la PWA solo muestra la cantidad y vuelve a subir lo que tenga


class Finish(BaseModel):
    # {"0": 132, "1": 7}: cantidad de pedazos que la PWA generó en cada parte.
    parts: dict[Annotated[int, Field(ge=0, lt=MAX_PARTES)], Annotated[int, Field(ge=0, le=MAX_PEDAZOS)]] = Field(
        max_length=MAX_PARTES_POR_GRABACION)


HEALTH_TIMEOUT_SEGUNDOS = 2
# Un ejecutor por chequeo: si el disco se cuelga, el hilo queda ocupado pero Postgres se sigue informando bien.
_EJECUTOR_POSTGRES = ThreadPoolExecutor(max_workers=2, thread_name_prefix="health-pg")
_EJECUTOR_DISCO = ThreadPoolExecutor(max_workers=2, thread_name_prefix="health-disco")


def _probar_postgres() -> None:
    timeout_ms = HEALTH_TIMEOUT_SEGUNDOS * 1000
    with pg.pool().connection(timeout=HEALTH_TIMEOUT_SEGUNDOS) as c:
        c.execute(f"SET LOCAL statement_timeout = {timeout_ms}")
        c.execute("SELECT 1")


def _probar_disco() -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=config.DATA_DIR, prefix=".health-", delete=True) as f:
        f.write(b"ok")
        f.flush()
        os.fsync(f.fileno())


async def _chequear(nombre: str, ejecutor: ThreadPoolExecutor, prueba) -> str | None:
    """None si la prueba anduvo; si no, el nombre de lo que falló (el detalle va al log, no a la respuesta)."""
    try:
        await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(ejecutor, prueba), HEALTH_TIMEOUT_SEGUNDOS)
    except Exception as e:  # noqa: BLE001 - cualquier falla (timeout incluido) es "no anda"
        logging.error("Health: falló %s (%s: %s)", nombre, type(e).__name__, e)
        return nombre
    return None


@app.get("/health")
async def health():
    *resultados, chequeos = await asyncio.gather(
        _chequear("postgres", _EJECUTOR_POSTGRES, _probar_postgres),
        _chequear("disco", _EJECUTOR_DISCO, _probar_disco),
        salud.chequeos_seguros(),
    )
    fallas = [f for f in resultados if f]
    # El código de estado depende SOLO de Postgres y disco: los chequeos (hilos, catálogo, cotización, gateway LiteLLM)
    # son para el monitoreo y no tumban deploys ni reinicios de Railway. "pipeline" queda también arriba por el monitor
    # de siempre; "todo_ok" junta todo para un monitor por palabra clave.
    cuerpo = {"ok": not fallas, "version": __version__, "stt": config.STT_PROVIDER, "llm": config.LLM_PROVIDER,
              "pipeline": chequeos.get("pipeline", pipeline.vivo()), "chequeos": chequeos,
              "todo_ok": not fallas and bool(chequeos) and all(chequeos.values())}
    if fallas:
        return JSONResponse({**cuerpo, "fallas": fallas}, status_code=503)
    return cuerpo


@app.post("/api/sessions")
def create_session(body: NewSession, username: str = Depends(auth)):
    if body.kind not in db.KINDS:
        raise HTTPException(422, f"kind debe ser uno de {db.KINDS}")
    # Un reintento del mismo client_id no es una grabación nueva: no gasta cuota.
    if not db.existe_session_de_cliente(username, body.client_id) and not limites.grabaciones_nuevas.consumir(username):
        raise HTTPException(429, GRABACIONES_DEL_DIA)
    return db.create_session(body.title.strip(), body.kind, talks.normalize_code(body.code), body.venue, body.speaker,
                             created_by=username, client_id=body.client_id, recorded_at=_hora_de_grabacion(body.recorded_at))


@app.get("/api/sessions", dependencies=[Depends(auth)])
def list_sessions():
    return db.list_sessions()


@app.get("/api/grabaciones/buscar", dependencies=[Depends(auth)])
def buscar_en_grabaciones(q: str = Query(min_length=2, max_length=fragmentos.LARGO_MAXIMO_CONSULTA)):
    """Fragmentos de lo grabado que responden a la consulta, con el segundo donde arrancan."""
    return {"disponible": db.vector_disponible, "resultados": fragmentos.buscar(q)}


@app.get("/api/sessions/{sid}")
def get_session(sid: str, username: str = Depends(auth)):
    s = _session_or_404(sid)
    s["voto"] = db.votos_resumen(sid, username)  # 👍/👎 del resumen (app/voto_resumen_api.py)
    s["blocks"] = db.get_blocks(sid)
    s["talk"] = talks.link(s.get("code"))  # {base, title} si el código es de una charla del catálogo
    s["es_mia"] = s.get("created_by") == username
    s["puede_borrar"] = grabaciones_api.puede_gestionar(s, username)  # también reintentar y compartir por link
    s["tiene_audio"] = _tiene_audio(s)
    return s


# --- escuchar la grabación ----------------------------------------------------------------------------
# El <audio> del reproductor no puede mandar el header Authorization: /audio/link (con Bearer, mismo permiso que ver
# la grabación) devuelve una URL firmada que vence, y /audio.m4a la sirve sin Bearer. El m4a se arma solo desde
# /audio/link, en segundo plano (202 mientras tanto: la PWA vuelve a preguntar); /audio.m4a sirve solo lo ya armado.
# Cualquier falla, el mismo 404.
AUDIO_NO_DISPONIBLE = "Audio no disponible"
AUDIO_CABECERAS = {"Cache-Control": "private, max-age=60", "Referrer-Policy": "no-referrer"}


def _en_prueba() -> bool:
    return sandbox.actual() is not None


def _tiene_audio(s: dict) -> bool:
    return config.AUDIO_REPRODUCTOR and s["status"] == "ready" and audio.hay_audio(s["id"], _en_prueba())


def _sigue_lista(sid: str):
    """Para el final de la transcodificación (corre en el contexto del pedido): ¿la grabación sigue lista?"""
    return lambda: (db.get_session(sid) or {}).get("status") == "ready"


@app.get("/api/sessions/{sid}/audio/link")
def audio_link(sid: str, username: str = Depends(auth)):
    """200 {url} con el m4a listo; 202 {preparando: true} mientras se arma en segundo plano."""
    limites.exigir_cupo(limites.links_audio, username, "audio")
    s = _session_or_404(sid)
    if not _tiene_audio(s):
        raise HTTPException(404, AUDIO_NO_DISPONIBLE)
    prueba = _en_prueba()
    estado = audio.preparar_m4a(sid, prueba, _sigue_lista(sid))
    if estado == audio.PREPARANDO:
        return JSONResponse({"preparando": True}, status_code=202)
    if estado != audio.LISTO:
        raise HTTPException(404, AUDIO_NO_DISPONIBLE)
    return {"url": f"/api/sessions/{sid}/audio.m4a?t={grabaciones_links.firmar_audio(sid, prueba)}"}


@app.get("/api/sessions/{sid}/audio.m4a", include_in_schema=False)
def audio_m4a(sid: str, t: str = ""):
    """Sin Bearer: vale el token firmado de /audio/link, y solo para su grabación. Sirve el m4a solo si ya está armado
    (nunca llama a ffmpeg); «Reintentar» lo borra, así que una grabación que dejó de estar lista da 404. FileResponse
    responde los Range (206) que pide el navegador al saltar; GzipSelectivo no comprime .m4a."""
    datos = grabaciones_links.verificar_audio(t) if config.AUDIO_REPRODUCTOR else None
    m4a = audio.m4a_listo(sid, datos[1]) if datos and datos[0] == sid else None
    if m4a is None:
        raise HTTPException(404, AUDIO_NO_DISPONIBLE)
    return FileResponse(m4a, media_type="audio/mp4", headers=AUDIO_CABECERAS)


@app.put("/api/sessions/{sid}/chunks/{part}/{seq}")
async def put_chunk(sid: str, part: int, seq: int, request: Request, username: str = Depends(auth)):
    if not (0 <= part < MAX_PARTES and 0 <= seq < MAX_PEDAZOS):
        raise HTTPException(422, "part/seq fuera de rango")
    data = await cuerpo.leer_con_tope(request, config.MAX_CHUNK_BYTES, "Pedazo demasiado grande")
    if not data:
        raise HTTPException(422, "Pedazo vacío")
    # Base y disco en el threadpool: en el event loop frenarían todos los demás pedidos (hay un solo worker).
    return await run_in_threadpool(_guardar_pedazo, sid, part, seq, data, username)


def _exigir_que_grabo(s: dict, username: str) -> None:
    """Subir audio: solo quien grabó (ni un admin, ni nadie en las viejas sin created_by, que ya no se graban)."""
    if s.get("created_by") is None or s["created_by"] != username:
        raise HTTPException(403, OTRA_CUENTA)


def _exigir_topes(s: dict, part: int, seq: int, nuevos: int) -> None:
    """413 si el pedazo pasa el tope de pedazos o de bytes de la grabación. Reemplazar un pedazo que ya estaba no suma."""
    if s["chunks_received"] < config.MAX_GRABACION_PEDAZOS and s["bytes_received"] + nuevos <= config.MAX_GRABACION_BYTES:
        return
    if seq not in db.chunk_index(s["id"]).get(part, set()):
        raise HTTPException(413, GRABACION_DEMASIADO_GRANDE)


def _guardar_pedazo(sid: str, part: int, seq: int, data: bytes, username: str) -> dict:
    s = _session_or_404(sid)
    _exigir_que_grabo(s, username)
    if s["status"] not in ("recording", "uploading", "error"):
        # Ya se está procesando: un pedazo tardío solo se acepta si ya lo teníamos (reintento idempotente).
        if seq in db.chunk_index(sid).get(part, set()):
            return {"ok": True, "duplicate": True}
        raise HTTPException(409, "La sesión ya se cerró")
    _exigir_topes(s, part, seq, len(data))
    path = audio.chunk_path(sid, part, seq)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)  # escritura atómica: un reintento nunca deja un archivo a medias
    db.record_chunk(sid, part, seq, len(data))
    return {"ok": True}


@app.post("/api/sessions/{sid}/finish")
def finish(sid: str, body: Finish, username: str = Depends(auth)):
    s = grabaciones_api.sesion_gestionable(sid, username)  # quien grabó o un admin (cerrar una que quedó colgada)
    if s["status"] in db.PROCESSING or s["status"] == "ready":
        return s
    have = db.chunk_index(sid)
    missing = {p: list(itertools.islice((q for q in range(n) if q not in have.get(p, set())), MAX_FALTANTES_INFORMADOS))
               for p, n in body.parts.items()}
    missing = {p: m for p, m in missing.items() if m}
    db.update_session(sid, expected_parts=body.parts)
    if missing:
        db.update_session(sid, status="uploading")
        raise HTTPException(409, {"message": "Faltan pedazos", "missing": missing})
    pipeline.enqueue(sid)
    return db.get_session(sid)


@app.post("/api/sessions/{sid}/retry")
def retry(sid: str, from_scratch: bool = False, username: str = Depends(auth)):
    s = grabaciones_api.sesion_gestionable(sid, username)
    # 409 solo si el worker la tiene de verdad: una que quedó colgada en un estado de proceso se puede reintentar.
    if s["status"] in db.PROCESSING and pipeline.en_el_worker(sid):
        raise HTTPException(409, YA_SE_PROCESA)
    limites.exigir_cupo(limites.reintentos_grabacion, username, "reintentos de grabaciones")
    if from_scratch:
        db.replace_blocks(sid, [])
    audio.olvidar_m4a(sid)  # el audio puede cambiar (pedazos tardíos): se vuelve a armar al escuchar
    pipeline.enqueue(sid)
    return db.get_session(sid)


@app.get("/api/sessions/{sid}/export.md", dependencies=[Depends(auth)])
def export_md(sid: str):
    s = _session_or_404(sid)
    md = pipeline.to_markdown(s, db.get_blocks(sid))
    return PlainTextResponse(md, media_type="text/markdown; charset=utf-8")


@app.delete("/api/sessions/{sid}")
def delete(sid: str, username: str = Depends(auth)):
    grabaciones_api.sesion_gestionable(sid, username)
    db.delete_session(sid)
    shutil.rmtree(audio.session_dir(sid), ignore_errors=True)
    return {"ok": True}


# --- PWA ---------------------------------------------------------------------------
@app.get("/sw.js")
def sw():
    # El service worker se sirve desde la raíz para controlar todo el sitio, sin caché HTTP.
    return FileResponse(config.WEB_DIR / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


# Staging se instala con otro ícono (colores invertidos) y otro nombre, así no se confunde con producción en el celular.
ICONOS_STAGING = config.WEB_DIR / "icons" / "stg"
NOMBRE_STAGING = "ReinventAR STG"


def _es_staging() -> bool:
    return (config.ENTORNO or "").lower() == "staging"


@app.get("/manifest.webmanifest")
def manifest():
    datos = json.loads((config.WEB_DIR / "manifest.webmanifest").read_text(encoding="utf-8"))
    if _es_staging():
        datos = {
            **datos,
            "name": NOMBRE_STAGING,
            "short_name": NOMBRE_STAGING,
            "icons": [{**i, "src": i["src"].replace("/icons/", "/icons/stg/", 1)} for i in datos["icons"]],
        }
    return JSONResponse(datos, media_type="application/manifest+json", headers={"Cache-Control": "no-cache"})


@app.get("/icons/{nombre}")
def icono(nombre: str):
    # index.html y el SW piden los íconos de siempre: en staging se sirven los de icons/stg si existen (iOS toma el
    # apple-touch-icon de acá). Solo nombres de archivo de esas carpetas: nada de rutas.
    carpetas = ([ICONOS_STAGING] if _es_staging() else []) + [config.WEB_DIR / "icons"]
    for carpeta in carpetas:
        archivos = {p.name: p for p in carpeta.iterdir() if p.is_file()}
        if nombre in archivos:
            return FileResponse(archivos[nombre], headers={"Cache-Control": "no-cache"})
    raise HTTPException(404)


class RevalidatedStaticFiles(StaticFiles):
    """La PWA (HTML/JS/CSS) se revalida en cada carga: con ETag el navegador recibe un 304 si no cambió,
    y después de un deploy toma la versión nueva en vez de reusar una copia vieja por caché heurística."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/", RevalidatedStaticFiles(directory=config.WEB_DIR, html=True), name="web")
