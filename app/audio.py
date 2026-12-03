"""Ensamblado y preparación del audio con ffmpeg.

La PWA graba con MediaRecorder en webm/opus y manda pedazos de ~10 s. Dentro de una
misma "parte" (una instancia de MediaRecorder) los pedazos se concatenan byte a byte y
forman un webm válido. Si la página se recarga y arranca otro MediaRecorder, empieza una
parte nueva con su propio header: por eso cada parte se decodifica por separado.
"""
import contextvars
import json
import logging
import shutil
import subprocess
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config, sandbox

log = logging.getLogger(__name__)


def dir_de(sid: str, prueba: bool) -> Path:
    """Carpeta de la grabación sid. Las del modo prueba van a otra carpeta, igual que sus datos van a otro schema."""
    base = config.DATA_DIR / "prueba" / "sessions" if prueba else config.SESSIONS_DIR
    return base / sid


def session_dir(sid: str) -> Path:
    """Carpeta de la grabación sid según el contexto del pedido (modo prueba o real)."""
    return dir_de(sid, sandbox.actual() is not None)


def _pedazo(carpeta: Path, part: int, seq: int) -> Path:
    return carpeta / "chunks" / f"{part:03d}" / f"{seq:06d}.webm"


def chunk_path(sid: str, part: int, seq: int) -> Path:
    return _pedazo(session_dir(sid), part, seq)


# Tope por llamada a ffmpeg/ffprobe: el pedazo más pesado (pasar a opus una charla larga) tarda bastante menos. Un audio
# corrupto que deja a ffmpeg colgado trabaría el único worker del pipeline y toda la cola detrás.
FFMPEG_TIMEOUT_S = 600


def _run(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT_S)
    except subprocess.TimeoutExpired as e:  # subprocess.run ya mató al proceso; la sesión termina en error, la cola sigue
        raise RuntimeError(f"ffmpeg tardó más de {FFMPEG_TIMEOUT_S} s: {' '.join(cmd[:3])}…") from e
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg falló: {' '.join(cmd[:3])}…\n{p.stderr[-1500:]}")
    return p


def duration(path: Path) -> float:
    p = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)])
    return float(json.loads(p.stdout)["format"].get("duration") or 0)


def _partes_a_wav(carpeta: Path, parts: dict, work: Path) -> list[str]:
    """Decodifica cada parte (sus pedazos de chunks/ pegados byte a byte) a un wav de 16 kHz mono dentro de work/ y
    devuelve los argumentos de entrada de ffmpeg para leerlas todas seguidas. La usan el pipeline y el reproductor:
    así el audio que se escucha tiene la misma línea de tiempo que la transcripción."""
    wavs = []
    for part in sorted(parts):
        raw = work / f"part-{part:03d}.webm"
        with raw.open("wb") as out:
            for seq in sorted(parts[part]):
                out.write(_pedazo(carpeta, part, seq).read_bytes())
        wav = work / f"part-{part:03d}.wav"
        # -fflags +genpts: el webm de MediaRecorder no trae duración ni cues.
        try:
            _run(["ffmpeg", "-y", "-v", "error", "-fflags", "+genpts", "-i", str(raw), "-ac", "1", "-ar", "16000", str(wav)])
        finally:
            raw.unlink(missing_ok=True)  # es una copia de chunks/: no se guarda (los originales siguen ahí)
        wavs.append(wav)
    if len(wavs) == 1:
        return ["-i", str(wavs[0])]
    lst = work / "concat.txt"
    lst.write_text("".join(f"file '{w.name}'\n" for w in wavs))
    return ["-f", "concat", "-safe", "0", "-i", str(lst)]


def _borrar_wavs(work: Path) -> None:
    for w in work.glob("part-*.wav"):
        w.unlink(missing_ok=True)


def assemble(sid: str, parts: dict) -> Path:
    """parts = {part: [seq,...]} → work/full.ogg (16 kHz mono opus)."""
    work = session_dir(sid) / "work"
    work.mkdir(parents=True, exist_ok=True)
    src = _partes_a_wav(session_dir(sid), parts, work)
    full = work / "full.ogg"
    _run(["ffmpeg", "-y", "-v", "error", *src, "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "24k", str(full)])
    _borrar_wavs(work)
    return full


# --- audio para escuchar (reproductor del detalle) ---------------------------------------------------------------
# El m4a se arma siempre desde los pedazos de chunks/ (work/full.ogg es un archivo en tránsito: el pipeline lo rehace
# en un reintento y lo borra al terminar), con la misma línea de tiempo que la transcripción, y se guarda fuera de work/.
# Se arma en segundo plano, en un ejecutor propio de pocos hilos: ningún pedido HTTP queda esperando a ffmpeg.
ESCUCHA_M4A = "escucha.m4a"
ESCUCHA_TRABAJO = "escucha-tmp"
MAX_TRANSCODIFICACIONES = 2  # a la vez; las demás esperan en la cola del ejecutor

LISTO, PREPARANDO, SIN_AUDIO, FALLO = "listo", "preparando", "sin_audio", "fallo"

_ejecutor = ThreadPoolExecutor(max_workers=MAX_TRANSCODIFICACIONES, thread_name_prefix="escucha")
_candado = threading.Lock()
# (prueba, sid) → True si un «Reintentar» invalidó la transcodificación en curso. Solo están las que corren: no crece.
_en_curso: dict[tuple[bool, str], bool] = {}
_fallidos: set[tuple[bool, str]] = set()  # la última transcodificación falló: el próximo pedido lo informa una vez


def pedazos_en_disco(carpeta: Path) -> dict[int, list[int]]:
    """{parte: [pedazos]} de chunks/, leído del disco (el reproductor no tiene el contexto de la base del modo prueba)."""
    partes: dict[int, list[int]] = {}
    for f in (carpeta / "chunks").glob("[0-9][0-9][0-9]/[0-9][0-9][0-9][0-9][0-9][0-9].webm"):
        partes.setdefault(int(f.parent.name), []).append(int(f.stem))
    return partes


def hay_audio(sid: str, prueba: bool) -> bool:
    """Si se puede armar (o ya está) el audio para escuchar la grabación."""
    carpeta = dir_de(sid, prueba)
    return (carpeta / ESCUCHA_M4A).exists() or bool(pedazos_en_disco(carpeta))


def m4a_listo(sid: str, prueba: bool) -> Path | None:
    """El m4a ya armado, o None. Nunca llama a ffmpeg."""
    m4a = dir_de(sid, prueba) / ESCUCHA_M4A
    return m4a if m4a.is_file() else None


def olvidar_m4a(sid: str) -> None:
    """Borra el m4a armado (después de «Reintentar» el audio puede cambiar) e invalida el que se esté armando."""
    prueba = sandbox.actual() is not None
    clave = (prueba, sid)
    with _candado:
        (dir_de(sid, prueba) / ESCUCHA_M4A).unlink(missing_ok=True)
        if clave in _en_curso:
            _en_curso[clave] = True
        _fallidos.discard(clave)


def preparar_m4a(sid: str, prueba: bool, sigue_valido: Callable[[], bool]) -> str:
    """LISTO si el m4a ya está; si no, lo encola (una sola vez por grabación) y devuelve PREPARANDO. SIN_AUDIO si no
    hay pedazos; FALLO si la última transcodificación falló (el próximo pedido la vuelve a intentar).
    `sigue_valido()` se consulta al terminar: si la grabación ya no está lista, el m4a se descarta."""
    if m4a_listo(sid, prueba):
        return LISTO
    clave = (prueba, sid)
    with _candado:
        if clave in _fallidos:
            _fallidos.discard(clave)
            return FALLO
        if clave in _en_curso:
            return PREPARANDO
        if not pedazos_en_disco(dir_de(sid, prueba)):
            return SIN_AUDIO
        _en_curso[clave] = False
    # copy_context: el hilo hereda el modo prueba del pedido, así sigue_valido() consulta el schema que corresponde.
    _ejecutor.submit(contextvars.copy_context().run, _transcodificar, sid, prueba, sigue_valido)
    return PREPARANDO


def _transcodificar(sid: str, prueba: bool, sigue_valido: Callable[[], bool]) -> None:
    clave = (prueba, sid)
    carpeta = dir_de(sid, prueba)
    destino = carpeta / ESCUCHA_M4A
    tmp = destino.with_name(destino.name + ".tmp")
    work = carpeta / ESCUCHA_TRABAJO
    try:
        work.mkdir(exist_ok=True)  # sin parents: si borraron la grabación mientras esperaba, no se recrea la carpeta
        _a_m4a(_partes_a_wav(carpeta, pedazos_en_disco(carpeta), work), tmp)
        valido = sigue_valido()
        with _candado:
            if valido and not _en_curso.get(clave):
                tmp.replace(destino)  # atómico: nunca se sirve un m4a a medias
    except Exception:  # noqa: BLE001 - cualquier falla (ffmpeg, timeout, disco) se informa al próximo pedido
        log.exception("No se pudo armar el audio para escuchar la grabación %s", sid)
        with _candado:
            _fallidos.add(clave)
    finally:
        tmp.unlink(missing_ok=True)
        shutil.rmtree(work, ignore_errors=True)
        with _candado:
            _en_curso.pop(clave, None)


def _a_m4a(src: list[str], tmp: Path) -> None:
    """AAC mono de 32 kbps con el índice al principio (faststart): el navegador puede saltar sin bajar todo."""
    _run(["ffmpeg", "-y", "-v", "error", *src, "-c:a", "aac", "-b:a", "32k", "-ac", "1",
          "-movflags", "+faststart", "-f", "mp4", str(tmp)])


def limpiar_trabajo(sid: str) -> None:
    """Borra work/ (full.ogg y lo que haya quedado) cuando la sesión ya está lista. chunks/ no se toca: es lo que usa
    «Reintentar desde cero» para volver a armar el audio."""
    shutil.rmtree(session_dir(sid) / "work", ignore_errors=True)


def split(full: Path, seconds: int) -> list[tuple[float, Path]]:
    """Corta en pedazos de `seconds` para respetar el límite de tamaño de las APIs de STT."""
    total = duration(full)
    out = []
    start = 0.0
    i = 0
    while start < total - 0.5:
        seg = full.parent / f"seg-{i:03d}.ogg"
        _run(["ffmpeg", "-y", "-v", "error", "-ss", str(start), "-t", str(seconds), "-i", str(full), "-c:a", "libopus", "-b:a", "24k", str(seg)])
        out.append((start, seg))
        start += seconds
        i += 1
    return out
