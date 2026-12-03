"""Propuesta visual: tokens, contraste AA, íconos SVG en vez de emojis y los bugs visuales de la auditoría.

No hay navegador en los tests: se verifica el CSS y el JS como texto (lo mismo que sirve la app)."""
import re
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "web"
TOKENS = (WEB / "css" / "tokens.css").read_text()
STYLES = (WEB / "styles.css").read_text()
JS = {p.name: p.read_text() for p in (WEB / "js").glob("*.js")}

AA = 4.5
EMOJIS_DE_UI = ["🟠", "🕒", "📍", "🎉", "📌", "⚠", "🟢", "🟡", "🔴"]


def _bloque(selector: str) -> dict[str, str]:
    """Variables CSS (--nombre: valor) del bloque `selector { ... }` de tokens.css."""
    inicio = TOKENS.index(selector + " {")
    cuerpo = TOKENS[inicio:TOKENS.index("\n  }", inicio)]
    return dict(re.findall(r"(--[\w-]+):\s*([^;]+);", cuerpo))


CLARO = _bloque(":root")
OSCURO = {**CLARO, **_bloque(':root[data-theme="dark"]')}


def _color(tema: dict[str, str], nombre: str) -> str:
    valor = tema[nombre].strip()
    while valor.startswith("var("):
        valor = tema[valor[4:-1]].strip()
    assert re.fullmatch(r"#[0-9a-f]{6}", valor), f"{nombre} = {valor}"
    return valor


def _luminancia(hex_: str) -> float:
    canales = [int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in canales]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contraste(a: str, b: str) -> float:
    la, lb = sorted([_luminancia(a), _luminancia(b)], reverse=True)
    return (la + 0.05) / (lb + 0.05)


CSS = re.sub(r"/\*.*?\*/", "", STYLES, flags=re.S)  # sin comentarios: pueden traer llaves o selectores de ejemplo


def _reglas() -> list[tuple[str, str]]:
    """(selector, cuerpo) de cada regla de styles.css, incluidas las que están dentro de @media."""
    return [(sel.strip(), cuerpo) for sel, cuerpo in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS)]


def _regla(selector: str) -> str:
    """Cuerpos (unidos, en orden) de las reglas cuyo selector es exactamente `selector`, no `.x selector` ni `selector.y`."""
    cuerpos = [cuerpo for sel, cuerpo in _reglas() if sel == selector]
    assert cuerpos, f"falta la regla {selector}"
    return "\n".join(cuerpos)


def _token(selector: str, propiedad: str) -> str:
    """Token de `propiedad` (color o background) en las reglas de `selector`; gana la última declaración, como en la cascada."""
    valores = re.findall(rf"(?<![-\w]){propiedad}:\s*var\((--[\w-]+)\)", _regla(selector))
    assert valores, f"{selector} no toma {propiedad} de un token"
    return valores[-1]


# --- tokens -------------------------------------------------------------------------------------------

def test_escala_tipografica_de_seis_pasos():
    esperado = {
        "--t-display": "700 28px/34px", "--t-title": "700 20px/26px", "--t-heading": "600 17px/23px",
        "--t-body": "400 16px/24px", "--t-small": "400 14px/20px", "--t-micro": "600 12px/16px",
    }
    for nombre, valor in esperado.items():
        assert CLARO[nombre].startswith(valor), nombre


def test_radios_y_tamano_de_toque():
    assert (CLARO["--radius-s"], CLARO["--radius-m"], CLARO["--radius-l"]) == ("6px", "12px", "16px")
    assert CLARO["--touch"] == "44px"


def test_en_oscuro_no_hay_sombras():
    assert OSCURO["--shadow-1"] == "none"
    assert OSCURO["--shadow-2"] == "none"


def test_el_evento_usa_info_y_no_el_violeta():
    assert CLARO["--event"] == "var(--info)"
    assert "#8a50f7" not in STYLES + TOKENS


# --- contraste ----------------------------------------------------------------------------------------

# Pares texto/fondo tal como los declara styles.css: (regla del texto, regla del fondo o token del fondo).
# Si una regla cambia de token, el test mide el par nuevo y no uno supuesto.
PARES_USADOS = [
    (".label", "--bg"), (".label", "--surface-1"),
    (".toast", ".toast"), (".toast-action", ".toast"),  # Deshacer sobre el fondo del toast
    (".ra-tag", ".ra-tag"), (".ra-tag.is-new", ".ra-tag.is-new"),
    (".countdown-banner", ".countdown-banner.is-soon"),  # el texto lo hereda de la franja base
    (".countdown-banner.is-urgent", ".countdown-banner.is-urgent"),
    (".countdown-banner.is-event", ".countdown-banner.is-event"),
    (".countdown-banner.is-live", ".countdown-banner.is-live"),
    (".ra-chip-on, .chipgroup input:checked + label", ".ra-chip-on, .chipgroup input:checked + label"),
    (".ra-pill-recording", ".ra-pill-recording"),
    (".ra-pill-uploading, .ra-pill-queued", ".ra-pill-uploading, .ra-pill-queued"),
    (".ra-pill-transcribing, .ra-pill-translating, .ra-pill-summarizing",
     ".ra-pill-transcribing, .ra-pill-translating, .ra-pill-summarizing"),
    (".ra-pill-ready", ".ra-pill-ready"), (".ra-pill-error", ".ra-pill-error"),
    (".ra-hint", ".ra-hint"), (".ra-hint.is-warn", ".ra-hint.is-warn"),
    (".ra-hint.is-error", ".ra-hint.is-error"), (".ra-hint.is-info", ".ra-hint.is-info"),
    (".ra-cite", ".ra-cite"), (".ra-cite.ra-moment-ref", ".ra-cite.ra-moment-ref"), (".ra-hit-time", ".ra-hit-time"),
    (".ra-check-list .is-ok strong", "--surface-1"), (".ra-check-list .is-fail strong", "--surface-1"),
    (".ra-ann.is-hero", ".ra-ann.is-hero"), (".ra-ann.is-hero .ra-card-meta, .ra-ann.is-hero .ra-ann-es", "--hero"),
    (".ra-ann.is-hero .ra-tag.is-new", ".ra-ann.is-hero .ra-tag.is-new"), (".ra-ann-cta", "--surface-2"),
    ('.ra-segtab[aria-selected="true"]', '.ra-segtab[aria-selected="true"]'),
    (".ra-pillselect-wrap:has(.is-on)", ".ra-pillselect.is-on"),  # el texto lo hereda del envoltorio
    (".ra-pass-eye", "--surface-1"),  # el ojo de las contraseñas, sobre el fondo del campo
]

# Lo elegido (chip, pestaña, «Agrupar») tiene que verse elegido en los dos temas: naranja suave con borde, no tinta
# llena (en oscuro la tinta es casi blanca y encandila) ni una superficie apenas distinta del fondo.
ACTIVOS = [  # (regla del estado activo, superficie que lo rodea)
    (".ra-chip-on, .chipgroup input:checked + label", "--surface-1"),
    ('.ra-segtab[aria-selected="true"]', "--surface-3"),
    (".ra-pillselect.is-on", "--surface-1"),
]


@pytest.mark.parametrize("regla,_alrededor", ACTIVOS, ids=[r for r, _ in ACTIVOS])
def test_lo_elegido_usa_el_naranja_suave(regla, _alrededor):
    assert _token(regla, "background") == "--brand-soft"


@pytest.mark.parametrize("tema", [CLARO, OSCURO], ids=["claro", "oscuro"])
@pytest.mark.parametrize("regla,alrededor", ACTIVOS, ids=[r for r, _ in ACTIVOS])
def test_el_borde_de_lo_elegido_se_distingue_del_fondo(tema, regla, alrededor):
    borde = re.findall(r"(?:border(?:-color)?:[^;]*?|box-shadow:[^;]*?)var\((--[\w-]+)\)", _regla(regla))
    assert borde, f"{regla} no tiene borde de un token"
    ratio = contraste(_color(tema, borde[-1]), _color(tema, alrededor))
    assert ratio >= 3, f"{borde[-1]} sobre {alrededor}: {ratio:.2f}:1 (WCAG 1.4.11 pide 3:1)"


@pytest.mark.parametrize("tema", [CLARO, OSCURO], ids=["claro", "oscuro"])
@pytest.mark.parametrize("texto,fondo", PARES_USADOS, ids=[f"{t} sobre {f}" for t, f in PARES_USADOS])
def test_texto_sobre_fondo_pasa_aa(tema, texto, fondo):
    color = _token(texto, "color")
    fondo_token = fondo if fondo.startswith("--") else _token(fondo, "background")
    ratio = contraste(_color(tema, color), _color(tema, fondo_token))
    assert ratio >= AA, f"{color} sobre {fondo_token}: {ratio:.2f}:1"


def test_ink_muted_tiene_mas_contraste_que_antes():
    assert contraste(_color(CLARO, "--ink-muted"), "#ffffff") > contraste("#6a6a6a", "#ffffff")
    assert contraste(_color(OSCURO, "--ink-muted"), _color(OSCURO, "--surface-1")) > contraste("#a3a3a3", "#1c1c1c")


def test_accion_del_toast_y_pill_listo_usan_los_tokens_aa():
    assert "var(--accent-on-ink)" in _regla(".toast-action")
    listo = _regla(".ra-pill-ready")
    assert "var(--on-success-soft)" in listo and "var(--success-soft)" in listo


# --- bugs visuales de la auditoría --------------------------------------------------------------------

def test_las_pestanas_se_pegan_debajo_del_encabezado_real():
    tabs = _regla(".tabs")
    assert "68px" not in tabs
    assert "var(--masthead-h" in tabs
    assert "--masthead-h" in JS["app.js"]


def test_un_solo_bloque_pegado_arriba():
    index = (WEB / "index.html").read_text()
    assert 'id="masthead"' in index
    pegadas = [(sel, cuerpo) for sel, cuerpo in _reglas() if re.search(r"position:\s*sticky", cuerpo)]
    abajo = {sel for sel, cuerpo in pegadas if re.search(r"(?<![-\w])bottom:", cuerpo)}
    # el encabezado (franjas + barra) y las pestañas, que se pegan debajo de él
    assert {sel for sel, _ in pegadas} - abajo == {".masthead", ".tabs"}
    # abajo, solo el reproductor de la grabación mientras está cargado, encima de la barra de navegación
    assert abajo == {".ra-detail-player:has(> .ra-rep.is-fijo)"}
    assert "var(--nav-h)" in _regla(".ra-detail-player:has(> .ra-rep.is-fijo)")


def test_ra_mono_tiene_regla():
    assert "var(--font-data)" in _regla(".ra-mono")


def test_barra_inferior_solida_sin_blur():
    assert "backdrop-filter:" not in STYLES


def test_momentos_del_chat_en_naranja_y_no_en_rojo_de_error():
    assert "var(--rec)" not in _regla(".ra-hit-time")
    assert "var(--brand-ink)" in _regla(".ra-cite.ra-moment-ref")


def test_el_ojo_de_la_contrasena_es_tactil_visible_y_deja_lugar_al_gestor():
    ojo = _regla(".ra-pass-eye")
    assert "var(--touch)" in ojo  # área táctil de 44 px
    assert "position: absolute" in ojo
    assert "outline" in _regla(".ra-pass-eye:focus-visible")  # foco visible
    # El gestor de contraseñas (NordPass, etc.) pone su ícono pegado al borde derecho del campo: el ojo se corre ese
    # hueco hacia adentro y el texto del input reserva lugar para los dos.
    hueco = int(re.search(r"--hueco-gestor:\s*(\d+)px", _regla(".ra-pass")).group(1))
    assert hueco >= 40
    assert "var(--hueco-gestor)" in ojo
    relleno = _regla(".ra-pass input")
    assert "padding-inline-end" in relleno and "var(--hueco-gestor)" in relleno and "var(--touch)" in relleno


def test_login_y_cambio_de_contrasena_usan_el_campo_con_ojo():
    app, cuenta = JS["app.js"], JS["account.js"]
    assert app.count("PasswordField(") == 1  # login
    assert cuenta.count("PasswordField(") == 3  # actual, nueva y repetir
    for nombre, codigo in (("app.js", app), ("account.js", cuenta)):
        assert 'type: "password"' not in codigo, f"{nombre} arma un campo de contraseña sin el ojo"


def test_el_horario_de_la_ficha_apila_en_mobile_y_va_en_tres_columnas_en_desktop():
    """La caja «Horario»: en un celular de ~400 px la sede se partía en una palabra por renglón (la columna de acciones se
    llevaba el ancho) y la pastilla «En tu itinerario» tapaba el final. Mobile primero: una columna, la sede a todo el
    ancho debajo de la hora y las acciones en otra fila; desde 768 px, hora | sede | acciones."""
    base = re.search(r"\.ra-slot \{([^}]*)\}", STYLES).group(1)  # la primera regla es la de mobile
    assert "grid-template-columns: 1fr" in base and "56px" not in base
    desktop = re.search(r"@media \(min-width: 768px\) \{\s*\.ra-slot \{([^}]*)\}", STYLES)
    assert desktop and "grid-template-columns: 56px 1fr auto" in desktop.group(1)
    # La hora va en una línea en mobile (hora y día juntos) y la columna con borde queda para desktop.
    assert "flex-direction: row" in re.search(r"\.ra-slot > \.ra-rail \{([^}]*)\}", STYLES).group(1)
    assert "flex-direction: column" in re.search(r"@media \(min-width: 768px\) \{[^@]*?\.ra-slot > \.ra-rail \{([^}]*)\}", STYLES, re.S).group(1)
    # Lo que viene después de las acciones (avisos de lleno) ocupa todo el ancho en los dos diseños.
    assert "grid-column: 1 / -1" in _regla(".ra-slot > :nth-child(n+4)")
    assert "min-width: 0" in _regla(".ra-slot-body")  # el texto largo envuelve en vez de empujar


def test_las_acciones_del_horario_van_siempre_en_una_fila_que_envuelve():
    ficha = JS["knowledge.js"]
    assert ficha.count("ra-slot-actions") == 1  # un solo envoltorio para En tu itinerario / Quitar / Cambiar / Agregar
    assert 'h("div", { class: "actions ra-slot-actions" }, action)' in ficha
    assert "flex-wrap: wrap" in _regla(".actions")  # y .actions envuelve


def test_pildora_de_filtro_de_44px():
    assert "var(--touch)" in _regla("button.ra-chip, .chipgroup label")


# --- íconos -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("nombre,codigo", sorted(JS.items()))
def test_sin_emojis_como_iconos(nombre, codigo):
    usados = [e for e in EMOJIS_DE_UI if e in codigo]
    assert not usados, f"{nombre} usa {usados}"


def _primer_argumento(codigo: str, abre: int) -> str:
    """Texto del primer argumento de la llamada cuyo paréntesis abre en `abre` (respeta paréntesis y comillas)."""
    nivel, comilla = 0, None
    for i in range(abre + 1, len(codigo)):
        c = codigo[i]
        if comilla:
            comilla = None if c == comilla and codigo[i - 1] != "\\" else comilla
        elif c in "\"'`":
            comilla = c
        elif c in "([{":
            nivel += 1
        elif c in ")]}" and nivel:
            nivel -= 1
        elif c in ",)" and not nivel:
            return codigo[abre + 1:i].strip()
    raise AssertionError("llamada sin cerrar")


def _literales_de_icono(expr: str) -> set[str]:
    """Strings de la expresión que pueden ser el nombre: las ramas de un ternario, no lo que se compara (=== "event")."""
    return {nombre for op, nombre in re.findall(r"([!=]==?\s*)?\"(\w+)\"", expr) if not op}


def _primeros_de(objeto: str, codigo: str) -> set[str]:
    """Primer elemento de cada arreglo de `const OBJETO = { clave: ["nombre", ...] }`."""
    cuerpo = re.search(rf"const {objeto} = \{{(.*?)\}};", codigo).group(1)
    return set(re.findall(r"\[\s*\"(\w+)\"", cuerpo))


def _iconos_dinamicos() -> dict[str, set[str]]:
    """Para cada argumento no literal de icon()/IconText(), los nombres que puede tomar."""
    todo = "\n".join(JS.values())
    hint = set(re.findall(r"\"(\w+)\"", re.search(r"const HINT_ICON = \{([^}]*)\}", JS["ui.js"]).group(1)))
    tema = re.search(r"const next = ([^;]+);", JS["app.js"]).group(1)
    kind = _primeros_de("KIND_ICON", JS["today.js"])
    reserva = set(re.findall(r"\"(\w+)\"", re.search(r"const ICONO = \{([^}]*)\}", JS["reservaEtiqueta.js"]).group(1)))
    explicitos = set(re.findall(r"\biconName:\s*\"(\w+)\"", todo))
    return {
        "slot.dataset.icon": set(re.findall(r'data-icon="(\w+)"', (WEB / "index.html").read_text())),
        "next": _literales_de_icono(tema),
        "iconName": hint | explicitos,  # Hint: por tono o explícito
        "it.iconName": explicitos,  # opciones del menú ⋯ (menu.js), declaradas con iconName: "..."
        "name": set(),  # dentro de IconText: sus llamadas se revisan una por una
        "ICONO[e.estado]": reserva,  # estado de reserva (reservaEtiqueta.js)
        "...KIND_ICON[s.kind]": kind, "KIND_ICON[s.kind][0]": kind,
    }


def test_cada_icono_usado_esta_definido():
    definidos = set(re.findall(r"^  (\w+): \"", JS["icons.js"], re.M))
    dinamicos = _iconos_dinamicos()
    usados, sin_resolver = set(), []
    for archivo, codigo in JS.items():
        for m in re.finditer(r"(?<!function )\b(?:icon|IconText)\(", codigo):
            expr = _primer_argumento(codigo, m.end() - 1)
            literales = _literales_de_icono(expr)
            if literales:
                usados |= literales
            elif expr in dinamicos:
                usados |= dinamicos[expr]
            else:
                sin_resolver.append(f"{archivo}: {expr}")
    assert not sin_resolver, f"ícono con nombre dinámico que el test no sabe resolver: {sin_resolver}"
    assert {"reloj", "eventos", "fijar", "claro", "oscuro", "caminar", "alerta"} <= usados  # countdown, tema y Hint
    assert usados - definidos == set()
    assert {"ubicacion", "reloj", "caminar", "alerta", "fijar", "llevar", "reproducir", "agregar", "cerrar",
            "listo", "externo"} <= definidos


GLIFOS_DE_UI = ["✕", "✓", "✗", "＋", "↗"]


@pytest.mark.parametrize("nombre,codigo", sorted(JS.items()))
def test_sin_glifos_como_iconos(nombre, codigo):
    # ✕ ✓ ＋ ↗ como texto de botón se ven distintos en cada sistema y el lector los lee raro: van con icon().
    sin_comentarios = re.sub(r"/\*.*?\*/|//[^\n]*", "", codigo, flags=re.S)
    usados = [g for g in GLIFOS_DE_UI if g in sin_comentarios]
    assert not usados, f"{nombre} usa {usados}"


def _modulos_del_arranque() -> set[str]:
    """Módulos que carga app.js, recorriendo sus imports estáticos."""
    vistos, pendientes = set(), ["app.js"]
    while pendientes:
        archivo = pendientes.pop()
        if archivo in vistos:
            continue
        vistos.add(archivo)
        pendientes += re.findall(r"""^(?:import|export)\b[^;]*?\bfrom\s*["']\./([\w.]+)["']""", JS[archivo], re.M)
    return vistos


def test_el_service_worker_precachea_todo_el_shell():
    sw = (WEB / "sw.js").read_text()
    shell = set(re.findall(r'"(/[^"]*)"', re.search(r"const SHELL = \[(.*?)\];", sw, re.S).group(1)))
    index = (WEB / "index.html").read_text()
    estilos = set(re.findall(r'<link rel="stylesheet" href="(/[^"?]+)"', index))
    modulos = {f"/js/{m}" for m in _modulos_del_arranque()}
    assert {"/css/tokens.css", "/css/base.css", "/styles.css"} <= estilos
    assert {"/js/countdown.js", "/js/notifications.js", "/js/adminLlm.js"} <= modulos  # el recorrido llega lejos
    assert (estilos | modulos) - shell == set()


def test_sin_tamanos_ni_radios_fuera_de_la_escala():
    # La letra sale de los 6 pasos (y --t-time / --t-data); los radios, de 6/12/16/pill. Solo quedan
    # los detalles de 2-3 px de barritas y del glifo de stop.
    assert re.findall(r"font:\s*\d{3}\s+\d+px", CSS) == []
    radios = [int(px) for valor in re.findall(r"border-radius:\s*([^;}]+)", CSS) for px in re.findall(r"(\d+)px", valor)]
    assert all(px <= 3 for px in radios), radios


def test_hint_de_info_con_su_tinte():
    regla = _regla(".ra-hint.is-info")
    assert "var(--info-soft)" in regla and "var(--on-info-soft)" in regla
    assert 'class: `ra-hint is-${tone}`' in JS["ui.js"]


def test_la_seccion_hoy_se_nombra_con_la_fecha():
    assert '"aria-labelledby": "hoy-title hoy-fecha"' in JS["today.js"]
    assert 'id: "hoy-fecha"' in JS["today.js"]


def test_buscar_muestra_la_tarjeta_completa_con_speakers_y_resumen():
    # Decisión de producto: en Filtrar se ve la charla entera (speakers, resumen, Leer más, Agregar), no una compacta.
    assert "compact" not in JS["explore.js"]
    assert "CompactCard" not in JS["itinerary.js"]
