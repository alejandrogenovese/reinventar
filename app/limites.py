"""Límite de intentos para las rutas públicas de login (contraseña y passkey): frena la fuerza bruta y que una ráfaga de
pedidos deje sin CPU al único worker (cada login con contraseña corre PBKDF2).

En memoria: la app corre con un solo worker de uvicorn (Dockerfile), así que alcanza y no suma tablas. Un reinicio
borra los contadores, lo que es aceptable para este caso.
"""
import threading
import time
from collections import deque

from fastapi import HTTPException

VENTANA_SEGUNDOS = 15 * 60
FALLOS_POR_USUARIO = 5        # intentos fallidos contra la misma cuenta en la ventana
FALLOS_POR_IP = 20            # intentos fallidos desde la misma IP (varias cuentas) en la ventana
PEDIDOS_PASSKEY_POR_IP = 30   # pedidos de challenge de passkey por IP en la ventana (cada uno escribe en la base)


class Limite:
    """Cuenta eventos por clave en una ventana deslizante. Seguro entre threads."""

    def __init__(self, maximo: int, ventana: float = VENTANA_SEGUNDOS):
        self.maximo = maximo
        self.ventana = ventana
        self._eventos: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _vigentes(self, clave: str, ahora: float) -> deque[float]:
        eventos = self._eventos.setdefault(clave, deque())
        while eventos and eventos[0] <= ahora - self.ventana:
            eventos.popleft()
        return eventos

    def purgar(self, ahora: float | None = None) -> None:
        """Saca las claves sin eventos en la ventana: claves que manda el cliente (cuentas tipeadas) no se acumulan."""
        with self._lock:
            ahora = ahora or time.monotonic()
            for clave in [k for k, ev in self._eventos.items() if not ev or ev[-1] <= ahora - self.ventana]:
                del self._eventos[clave]

    def excedido(self, clave: str, ahora: float | None = None) -> bool:
        with self._lock:
            return len(self._vigentes(clave, ahora or time.monotonic())) >= self.maximo

    def sumar(self, clave: str, ahora: float | None = None) -> None:
        with self._lock:
            self._vigentes(clave, ahora or time.monotonic()).append(ahora or time.monotonic())

    def consumir(self, clave: str) -> bool:
        """Anota un uso si todavía hay cupo y devuelve True; si ya se llegó al máximo, devuelve False sin anotar.
        Revisa y anota bajo el mismo lock: dos pedidos simultáneos no se cuelan los dos por el último lugar."""
        with self._lock:
            ahora = time.monotonic()
            eventos = self._vigentes(clave, ahora)
            if len(eventos) >= self.maximo:
                return False
            eventos.append(ahora)
            return True

    def devolver(self, clave: str) -> None:
        """Deshace un consumir(): el uso reservado no contó (por ejemplo, la contraseña era correcta)."""
        with self._lock:
            eventos = self._eventos.get(clave)
            if eventos:
                eventos.pop()

    def limpiar(self, clave: str) -> None:
        with self._lock:
            self._eventos.pop(clave, None)

    def reiniciar(self) -> None:
        with self._lock:
            self._eventos.clear()


fallos_usuario = Limite(FALLOS_POR_USUARIO)
fallos_ip = Limite(FALLOS_POR_IP)
pedidos_passkey = Limite(PEDIDOS_PASSKEY_POR_IP)

# Endpoints que gastan LLM/STT, por usuario. Los topes son holgados para uso real en el evento (alguien que prueba
# varias búsquedas seguidas no los toca) y frenan a un script o una cuenta comprometida que queme crédito.
# Ventana de 10 minutos para lo que se usa en ráfagas (buscar, preguntar) y de 1 hora para lo pesado.
VENTANA_CORTA = 10 * 60
VENTANA_LARGA = 60 * 60
BUSQUEDAS_NL_POR_USUARIO = 30      # /api/k/explore/parse: un LLM chico por búsqueda en lenguaje natural
PREGUNTAS_POR_USUARIO = 20         # /api/k/ask
FICHAS_POR_USUARIO = 40            # /api/k/briefing (en caché por usuario; solo cuenta cuando se pide de nuevo)
ENTREVISTA_POR_USUARIO = 60        # repreguntas, ficha y audio de la entrevista: ~12 audios + ajustes
ITINERARIOS_POR_USUARIO = 10       # /api/itinerary/generate: cada uno es una llamada grande al LLM
ADMIN_LINKS_POR_USUARIO = 30       # vista previa y guardado de eventos por link (admin)
FOTOS_CONVERSOR_POR_USUARIO = 30   # /api/conversor/foto: una llamada con imagen al LLM por foto

# Endpoints que consultan APIs pagas de Google o el LLM sin ser búsquedas: topes para uso humano, no para scripts.
GUIADO_POR_USUARIO = 60            # /api/itinerary/guided/next: razones del LLM por cada paso del armado guiado
AUTOCOMPLETAR_POR_USUARIO = 200    # /api/places/autocomplete: una consulta cada pocas letras tipeadas
LUGARES_POR_USUARIO = 40           # Mis eventos con un lugar de Google nuevo: un Place Details por alta o edición

busquedas_nl = Limite(BUSQUEDAS_NL_POR_USUARIO, VENTANA_CORTA)
preguntas = Limite(PREGUNTAS_POR_USUARIO, VENTANA_CORTA)
briefings = Limite(FICHAS_POR_USUARIO, VENTANA_LARGA)
entrevista = Limite(ENTREVISTA_POR_USUARIO, VENTANA_LARGA)
itinerarios = Limite(ITINERARIOS_POR_USUARIO, VENTANA_LARGA)
admin_links = Limite(ADMIN_LINKS_POR_USUARIO, VENTANA_LARGA)
fotos_conversor = Limite(FOTOS_CONVERSOR_POR_USUARIO, VENTANA_LARGA)
guiado = Limite(GUIADO_POR_USUARIO, VENTANA_CORTA)
autocompletar = Limite(AUTOCOMPLETAR_POR_USUARIO, VENTANA_CORTA)
lugares = Limite(LUGARES_POR_USUARIO, VENTANA_LARGA)

# Grabaciones (app/main.py). Cuota diaria de grabaciones nuevas: un día de re:Invent son 6-8 charlas y alguna que se
# corta y se vuelve a empezar; 40 sobra. Los reintentos rehacen STT y LLM de una grabación entera: 15 por hora.
VENTANA_DIA = 24 * 60 * 60
GRABACIONES_NUEVAS_POR_DIA = 40
REINTENTOS_GRABACION_POR_USUARIO = 15

grabaciones_nuevas = Limite(GRABACIONES_NUEVAS_POR_DIA, VENTANA_DIA)
reintentos_grabacion = Limite(REINTENTOS_GRABACION_POR_USUARIO, VENTANA_LARGA)

# Links al audio de una grabación (/api/sessions/<sid>/audio/link): mientras se arma el m4a la PWA pregunta cada 2 s,
# así que el cupo es holgado; frena a un script que lo use para disparar transcodificaciones.
LINKS_AUDIO_POR_USUARIO = 120
VENTANA_LINKS_AUDIO = 5 * 60
links_audio = Limite(LINKS_AUDIO_POR_USUARIO, VENTANA_LINKS_AUDIO)

# «Personas que conocí» (app/personas_api.py): altas nuevas por hora. En un after o un almuerzo se cargan varias seguidas;
# 60 por hora sobra para eso y frena a un script que llene la tabla (además está el tope total de app/personas.py).
PERSONAS_NUEVAS_POR_USUARIO = 60
personas_nuevas = Limite(PERSONAS_NUEVAS_POR_USUARIO, VENTANA_LARGA)

# Páginas públicas del resumen de una grabación (/c/<token>), por IP: alcanza para que un grupo abra el link desde la misma
# red del evento y frena a quien pruebe tokens al azar (igual no puede fabricar uno sin la clave).
LINKS_GRABACION_POR_IP = 120
links_grabacion = Limite(LINKS_GRABACION_POR_IP, VENTANA_CORTA)

# Mails (app/mail_api.py): cada envío cuesta (y un abuso puede quemar la reputación del remitente). Por usuario y por
# dirección para el código de verificación; por IP y por cuenta pedida para «¿Olvidaste tu contraseña?» (esta cuenta se
# suma exista o no la cuenta, así el 429 no dice nada de quién existe).
MAILS_VERIFICACION_POR_USUARIO = 5
MAILS_POR_DESTINO = 5
OLVIDE_POR_IP = 10
OLVIDE_POR_CUENTA = 3
CODIGOS_RECUPERACION_POR_USUARIO = 3  # por cuenta ya resuelta: pedirla por usuario y por mail cuenta igual
RESTABLECER_POR_IP = 20

mails_verificacion = Limite(MAILS_VERIFICACION_POR_USUARIO, VENTANA_LARGA)
mails_destino = Limite(MAILS_POR_DESTINO, VENTANA_LARGA)
olvide_ip = Limite(OLVIDE_POR_IP)
olvide_cuenta = Limite(OLVIDE_POR_CUENTA, VENTANA_LARGA)
codigos_recuperacion = Limite(CODIGOS_RECUPERACION_POR_USUARIO, VENTANA_LARGA)
restablecer_ip = Limite(RESTABLECER_POR_IP)


def demasiados_intentos() -> HTTPException:
    return HTTPException(429, "Demasiados intentos. Esperá unos minutos y probá de nuevo.")


def _demasiados_pedidos(limite: Limite, accion: str) -> HTTPException:
    minutos = max(1, round(limite.ventana / 60))
    return HTTPException(429, f"Hiciste muchos pedidos de {accion} en poco tiempo. "
                              f"Esperá unos minutos (el límite se renueva cada {minutos} min) y probá de nuevo.")


def exigir_cupo(limite: Limite, usuario: str, accion: str) -> None:
    """Gasta un uso del usuario o corta con 429 y un mensaje claro. Se llama antes de usar el LLM o el STT."""
    if not limite.consumir(usuario):
        raise _demasiados_pedidos(limite, accion)


def verificar_cupo(limite: Limite, usuario: str, accion: str) -> None:
    """Corta con 429 si el usuario ya agotó el cupo, sin gastar nada. Para cuando el uso se anota después
    (con limite.sumar), porque solo algunos pedidos llegan de verdad al LLM."""
    if limite.excedido(usuario):
        raise _demasiados_pedidos(limite, accion)


TODOS = (fallos_usuario, fallos_ip, pedidos_passkey, busquedas_nl, preguntas, briefings, entrevista, itinerarios,
         admin_links, links_grabacion, fotos_conversor, mails_verificacion, mails_destino, olvide_ip, olvide_cuenta,
         restablecer_ip, codigos_recuperacion, grabaciones_nuevas, reintentos_grabacion, guiado, autocompletar,
         lugares, personas_nuevas, links_audio)


def reiniciar_todo() -> None:
    """Para los tests: cada test arranca sin intentos acumulados."""
    for limite in TODOS:
        limite.reiniciar()
