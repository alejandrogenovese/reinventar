// Escuchar una grabación con subtítulos: reproductor (pausa, ±15 s, velocidad, barra) y un recuadro negro con la
// traducción del tramo que suena. El audio se pide recién al tocar «Escuchar»: /audio/link (con Bearer) devuelve una
// URL firmada que vence, porque un <audio> no puede mandar el header Authorization (app/main.py). La primera vez el
// servidor arma el audio en segundo plano y contesta 202: se vuelve a preguntar cada 2 s.
import { ApiError, Sessions } from "./api.js";
import { icon } from "./icons.js";
import { clock, h } from "./ui.js";

const SALTO_S = 15;
const MARGEN_FIN_S = 2; // pasado el fin de un bloque por más que esto, el recuadro dice que no hay audio transcripto
const VELOCIDADES = [1, 1.25, 1.5, 2];
const CLAVE_SUBTITULOS = "ra:subtitulos";
const IDIOMAS = [["es", "Castellano"], ["en", "Inglés"]];
const MSG_ERROR = "No se pudo cargar el audio. Probá de nuevo.";
const MSG_SIN_CONEXION = "Para escuchar necesitás conexión.";
const MSG_TOCAR = "Tocá ▶ para escuchar.";
const PREPARANDO = "Preparando el audio…";
const CARGANDO = "Cargando…";
const SONDEO_MS = 2000;
const SONDEO_TOPE_MS = 3 * 60 * 1000;
const SIN_AUDIO = "— sin audio —";
// Recuadro de subtítulos: en un teléfono de 360 px el texto tiene 286 px de ancho y, a 18 px, entran 3 líneas de hasta
// 76 caracteres (medido con frases reales en Chrome). Se deja un margen.
export const TRAMO_MAX = 74;
const HUERFANO_MIN = 25; // un tramo más corto que esto, al final de una oración, se lee como un resto suelto
const PAUSAS = ",;:";
const BONO_PAUSA = 18; // cuántos caracteres de distancia al punto parejo vale cortar en una pausa
const PALABRAS_DEBILES = new Set(["y", "e", "o", "u", "ni", "que", "de", "del", "la", "el", "los", "las", "un", "una",
  "sus", "su", "a", "en", "con", "por", "para", "al", "lo", "se"]);
const TRAMO_MIN_S = 1.5; // cada tramo queda en pantalla al menos esto…
const TRAMO_MAX_S = 6; // …y como mucho esto, cuando el bloque lo permite

/** El bloque que suena en el segundo `t` (búsqueda binaria sobre start_s), o null antes del primero o en un hueco. */
export function bloqueActual(blocks, t) {
  if (!blocks?.length || !(t >= blocks[0].start_s)) return null;
  let lo = 0;
  let hi = blocks.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (blocks[mid].start_s <= t) lo = mid; else hi = mid - 1;
  }
  const b = blocks[lo];
  return t > b.end_s + MARGEN_FIN_S ? null : b;
}

/** Texto del recuadro para el bloque en el idioma elegido: sin traducción, el inglés con «(original)». */
export function textoSubtitulo(bloque, idioma) {
  if (!bloque) return { texto: SIN_AUDIO, original: false };
  if (idioma === "en" || !bloque.es) return { texto: bloque.en, original: idioma !== "en" };
  return { texto: bloque.es, original: false };
}

/** ¿El tramo termina en una palabra que no puede cerrar una línea («de», «y», «sus»…)? Con puntuación pegada no cuenta. */
function terminaDebil(trozo) {
  return PALABRAS_DEBILES.has(trozo.slice(trozo.lastIndexOf(" ") + 1).toLowerCase());
}

/** Corta greedy por palabras: último recurso para una oración que no tiene dónde cortarse bien. */
function porPalabras(texto, max) {
  return texto.split(" ").reduce((acc, w) => {
    const ultima = acc.at(-1);
    return ultima !== undefined && ultima.length + 1 + w.length <= max ? [...acc.slice(0, -1), `${ultima} ${w}`] : [...acc, w];
  }, []);
}

/** El mejor espacio donde cortar entre `desde` y el máximo: cerca del punto que deja los pedazos parejos, mejor después
 * de una coma, punto y coma o dos puntos. {corte, nivel}: nivel 0 sin palabra débil al final ni pedazos huérfanos, 1 sin
 * palabra débil, 2 cualquiera que entre; undefined si no entra ninguno. */
function mejorCorte(oracion, espacios, desde, restantes, max) {
  const ideal = desde + (oracion.length - desde) / (restantes + 1);
  const posibles = espacios.filter((c) => c > desde && c - desde <= max && oracion.length - c - 1 <= restantes * max);
  const bueno = (c) => !terminaDebil(oracion.slice(desde, c));
  const sinHuerfanos = (c) => c - desde >= HUERFANO_MIN && oracion.length - c - 1 >= HUERFANO_MIN * restantes;
  const niveles = [posibles.filter((c) => bueno(c) && sinHuerfanos(c)), posibles.filter(bueno), posibles];
  const nivel = niveles.findIndex((n) => n.length);
  if (nivel < 0) return undefined;
  const puntaje = (c) => Math.abs(c - ideal) - (PAUSAS.includes(oracion[c - 1]) ? BONO_PAUSA : 0);
  const corte = niveles[nivel].reduce((mejor, c) => (puntaje(c) < puntaje(mejor) ? c : mejor));
  return { corte, nivel };
}

/** Parte una oración en `n` tramos parejos: {piezas, nivel} con el peor nivel de sus cortes, o null si no entra. */
function partirEn(oracion, n, max) {
  const espacios = [...oracion.matchAll(/ /g)].map((m) => m.index);
  const cortes = [];
  let peor = 0;
  for (let k = 1; k < n; k++) {
    const elegido = mejorCorte(oracion, espacios, cortes.length ? cortes.at(-1) + 1 : 0, n - k, max);
    if (!elegido) return null;
    cortes.push(elegido.corte);
    peor = Math.max(peor, elegido.nivel);
  }
  const piezas = [0, ...cortes.map((c) => c + 1)].map((desde, i) => oracion.slice(desde, cortes[i] ?? oracion.length));
  return piezas.every((p) => p.length <= max) ? { piezas, nivel: peor } : null;
}

/** Parte una oración larga en N = ceil(largo / max) tramos de largo parejo. Si con N no hay cómo cortar sin dejar una
 * palabra débil al final (o un huérfano), prueba con uno o dos tramos más. */
function partirOracion(oracion, max) {
  const minimo = Math.ceil(oracion.length / max);
  const intentos = [0, 1, 2].map((extra) => partirEn(oracion, minimo + extra, max)).filter(Boolean);
  const elegido = intentos.find((i) => i.nivel === 0) || intentos.find((i) => i.nivel === 1) || intentos[0];
  return elegido ? elegido.piezas : porPalabras(oracion, max);
}

/** Corta `texto` en tramos de hasta `max` caracteres para el recuadro. Nunca junta dos oraciones; una oración que no
 * entra se parte en tramos de largo parejo, cortando en una pausa (coma, punto y coma, dos puntos) si hay una cerca, sin
 * dejar una palabra débil al final de un tramo ni un pedazo huérfano. El texto no se toca: solo se corta. */
export function tramos(texto, max = TRAMO_MAX) {
  const limpio = String(texto || "").replace(/\s+/g, " ").trim();
  if (!limpio) return [];
  return limpio.split(/(?<=[.!?…])\s+/).flatMap((o) => (o.length <= max ? [o] : partirOracion(o, max)));
}

/** Segundos de cada tramo dentro de un bloque de `dur` segundos: proporcional al largo, entre TRAMO_MIN_S y TRAMO_MAX_S
 * si el bloque lo permite (lo que sobra o falta se reparte entre los demás). Más corto que N × mínimo: proporcional. */
export function duracionesDeTramos(partes, dur) {
  const pesos = partes.map((p) => Math.max(p.length, 1));
  const n = pesos.length;
  const proporcional = (indices, tiempo) => {
    const suma = indices.reduce((acc, i) => acc + pesos[i], 0);
    return new Map(indices.map((i) => [i, (tiempo * pesos[i]) / suma]));
  };
  const todos = pesos.map((_, i) => i);
  if (!n || dur < n * TRAMO_MIN_S) return n ? todos.map((i) => proporcional(todos, dur).get(i)) : [];
  const maximo = Math.max(TRAMO_MAX_S, dur / n);
  let fijos = new Map();
  for (let libres = todos; libres.length; libres = todos.filter((i) => !fijos.has(i))) {
    const resto = dur - [...fijos.values()].reduce((x, y) => x + y, 0);
    const prop = proporcional(libres, resto);
    // Primero los que no llegan al mínimo (subirlos les quita a los demás); después, los que pasan el máximo.
    const cortos = libres.filter((i) => prop.get(i) < TRAMO_MIN_S);
    const largos = cortos.length ? [] : libres.filter((i) => prop.get(i) > maximo);
    if (!cortos.length && !largos.length) return todos.map((i) => fijos.get(i) ?? prop.get(i));
    fijos = new Map([...fijos, ...cortos.map((i) => [i, TRAMO_MIN_S]), ...largos.map((i) => [i, maximo])]);
  }
  // Todos quedaron en un tope: el bloque no permite el máximo (muchos tramos cortos y uno largo). Lo que sobra va a los
  // que están en el máximo, así el bloque se cubre entero.
  const sobra = dur - [...fijos.values()].reduce((x, y) => x + y, 0);
  const receptores = todos.filter((i) => fijos.get(i) === maximo);
  const extra = receptores.length ? proporcional(receptores, sobra) : new Map();
  return todos.map((i) => fijos.get(i) + (extra.get(i) ?? 0));
}

/** El tramo de `partes` que suena en `t` dentro del bloque [inicio, fin], según duracionesDeTramos. */
export function tramoEn(partes, inicio, fin, t) {
  if (partes.length <= 1) return 0;
  const duraciones = duracionesDeTramos(partes, Math.max(fin - inicio, 0.001));
  let acum = inicio;
  for (let i = 0; i < duraciones.length; i++) {
    acum += duraciones[i];
    if (t < acum) return i;
  }
  return partes.length - 1;
}

/** «1x», «1,25x»: como se lee en castellano. */
export const velocidadTexto = (v) => `${String(v).replace(".", ",")}x`;

function leerIdioma() {
  try { return localStorage.getItem(CLAVE_SUBTITULOS) === "en" ? "en" : "es"; } catch { return "es"; }
}

function guardarIdioma(idioma) {
  try { localStorage.setItem(CLAVE_SUBTITULOS, idioma); } catch { /* modo privado o sin almacenamiento: no se recuerda */ }
}

const esperar = (ms) => new Promise((r) => setTimeout(r, ms));

const sinConexion = (e) => (typeof navigator !== "undefined" && navigator.onLine === false) || (e instanceof ApiError && e.status === 0);

/**
 * Reproductor de la grabación `sid`. `onBloque(start_s | null)` avisa cuando cambia el bloque que suena; `inicio` (en
 * segundos) es dónde arrancar al cargar, sin reproducir solo. Devuelve el elemento con `irA(segundos)` y `dispose()`.
 */
export function Reproductor({ sid, blocks, titulo, codigo, inicio = null, onBloque = () => {} }) {
  const audio = h("audio", { preload: "none" });
  let idioma = leerIdioma();
  let actual; // bloque y tramo en el recuadro (undefined: todavía no se pintó)
  let avisado; // el último start_s que se le pasó a onBloque: solo se avisa con el audio cargado
  let cargado = false;
  let reintentado = false;
  let pendiente = inicio; // segundo al que ir cuando haya metadata
  let velocidad = 0;
  let cerrado = false;
  let arrastrando = false; // mientras se arrastra la barra, el audio no la pisa

  const estado = h("p", { class: "caption ra-rep-estado", role: "status" });
  // El ▶ grande es también «Escuchar»: los controles ocupan su lugar desde el principio y no saltan al cargar.
  const tocar = h("button", { type: "button", class: "ra-rep-play", onclick: () => (!cargado || audio.paused ? reproducir() : audio.pause()) });
  const vel = h("button", { type: "button", class: "ra-rep-vel", onclick: cambiarVelocidad });
  const idiomaCorto = h("button", { type: "button", class: "ra-rep-vel ra-rep-idioma-corto",
    onclick: () => elegirIdioma(idioma === "es" ? "en" : "es") });
  const atras = h("button", { type: "button", class: "ra-rep-salto", "aria-label": "Atrás 15 segundos", disabled: true,
    onclick: () => saltar(-SALTO_S) }, icon("atras15", 28));
  const adelante = h("button", { type: "button", class: "ra-rep-salto", "aria-label": "Adelante 15 segundos", disabled: true,
    onclick: () => saltar(SALTO_S) }, icon("adelante15", 28));
  const barra = h("input", { type: "range", class: "ra-rep-barra", min: "0", max: "0", step: "1", value: "0", "aria-label": "Posición",
    disabled: true,
    oninput: () => { arrastrando = true; tiempoActual.textContent = clock(Number(barra.value)); },
    onchange: () => { arrastrando = false; irA(Number(barra.value)); } });
  const tiempoActual = h("span", { class: "ra-mono ra-rep-tiempo" });
  const tiempoTotal = h("span", { class: "ra-mono ra-rep-tiempo" });
  const controles = h("div", { class: "ra-rep-controles" },
    h("div", { class: "ra-rep-botones" }, idiomaCorto, atras, tocar, adelante, vel),
    h("div", { class: "ra-rep-linea" }, barra, h("div", { class: "ra-rep-tiempos" }, tiempoActual, tiempoTotal)));
  const fraseEl = h("span", { class: "ra-rep-frase" });
  const texto = h("p", { class: "ra-rep-texto" }, fraseEl);
  const recuadro = h("div", { class: "ra-rep-sub", "aria-live": "polite" }, texto);
  const opciones = IDIOMAS.map(([valor, nombre]) => h("button", { type: "button", class: "ra-chip", "data-idioma": valor,
    onclick: () => elegirIdioma(valor) }, nombre));
  const selector = h("div", { class: "ra-rep-idioma", role: "group", "aria-label": "Subtítulos" },
    h("span", { class: "caption" }, "Subtítulos:"), opciones);
  const el = h("section", { class: "ra-rep", "aria-label": "Escuchar la grabación" }, controles, recuadro, selector, estado, audio);

  // --- pintar ---------------------------------------------------------------------------------------------
  function pintarPlay() {
    const sonando = audio.paused === false;
    tocar.replaceChildren(icon(sonando ? "pausa" : "reproducir", 32));
    tocar.setAttribute("aria-label", sonando ? "Pausar" : cargado ? "Reproducir" : "Escuchar");
  }

  function pintarVelocidad() {
    vel.textContent = velocidadTexto(VELOCIDADES[velocidad]);
    vel.setAttribute("aria-label", `Velocidad: ${velocidadTexto(VELOCIDADES[velocidad])}`);
  }

  const total = () => (Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : blocks.at(-1)?.end_s || 0);

  function pintarTiempo() {
    barra.max = String(Math.floor(total()));
    if (arrastrando) return;
    barra.value = String(Math.floor(audio.currentTime || 0));
    tiempoActual.textContent = clock(audio.currentTime);
    tiempoTotal.textContent = clock(total());
  }

  function pintarSubtitulo(t, forzar = false) {
    const b = bloqueActual(blocks, t);
    const clave = b ? b.start_s : null;
    if (cargado && clave !== avisado) { avisado = clave; onBloque(clave); }
    const { texto: frase, original } = textoSubtitulo(b, idioma);
    const partes = b ? tramos(frase) : [frase];
    const n = b ? tramoEn(partes, b.start_s, b.end_s, t) : 0;
    const claveTramo = `${clave}:${n}`;
    if (claveTramo === actual && !forzar) return;
    actual = claveTramo;
    fraseEl.replaceChildren(partes[n] || "", original ? h("span", { class: "ra-rep-original" }, " (original)") : "");
    texto.lang = b && (idioma === "en" || !b.es) ? "en" : "es";
  }

  function pintarIdioma() {
    for (const b of opciones) {
      const on = b.getAttribute("data-idioma") === idioma;
      b.className = on ? "ra-chip ra-chip-on" : "ra-chip";
      b.setAttribute("aria-pressed", String(on));
    }
    const nombre = IDIOMAS.find(([valor]) => valor === idioma)[1];
    idiomaCorto.textContent = idioma.toUpperCase();
    idiomaCorto.setAttribute("aria-label", `Subtítulos: ${nombre}. Tocá para cambiar`);
  }

  function avisar(msg) { estado.textContent = msg; }

  // --- acciones -------------------------------------------------------------------------------------------
  /** La URL firmada; mientras el servidor arma el audio (202) vuelve a preguntar, con un tope. */
  async function pedirUrl() {
    if (typeof navigator !== "undefined" && navigator.onLine === false) throw new ApiError(0, MSG_SIN_CONEXION);
    const tope = Date.now() + SONDEO_TOPE_MS;
    for (;;) {
      const r = await Sessions.audioLink(sid);
      if (r?.url) return r.url;
      if (cerrado || Date.now() >= tope) throw new Error("El audio no estuvo listo a tiempo");
      avisar(PREPARANDO);
      await esperar(SONDEO_MS);
    }
  }

  async function cargar(reproducirAlCargar) {
    tocar.disabled = true;
    tocar.setAttribute("aria-busy", "true");
    avisar(CARGANDO);
    try {
      audio.src = await pedirUrl();
      if (cerrado) return;
      cargado = true;
      reintentado = false;
      avisar("");
      for (const control of [atras, adelante, barra]) control.disabled = false;
      el.classList.toggle("is-fijo", true); // cargado: queda fijo abajo mientras se recorre la transcripción
      pintarPlay();
      if (reproducirAlCargar) reproducir(); else audio.load();
    } catch (e) {
      if (!cerrado) avisar(sinConexion(e) ? MSG_SIN_CONEXION : MSG_ERROR);
    } finally {
      tocar.disabled = false;
      tocar.setAttribute("aria-busy", "false");
    }
  }

  function reproducir() {
    if (!cargado) { void cargar(true); return; }
    audio.play()?.catch?.((e) => {
      // iOS rechaza el play si se perdió el gesto mientras se pedía el link: el reproductor queda listo y el próximo
      // toque en ▶ ya es directo. Otros rechazos (AbortError al cambiar el src) los cubre el evento error.
      if (e?.name !== "NotAllowedError" || cerrado) return;
      tocar.classList.toggle("is-destacado", true);
      avisar(MSG_TOCAR);
    });
  }

  function irA(segundos, { sonar = false } = {}) {
    const t = Math.max(0, Number(segundos) || 0);
    if (audio.readyState >= 1) audio.currentTime = Math.min(t, total()); else pendiente = t;
    pintarSubtitulo(t);
    pintarTiempo();
    if (sonar) reproducir();
  }

  const saltar = (delta) => irA((audio.currentTime || 0) + delta);

  function cambiarVelocidad() {
    velocidad = (velocidad + 1) % VELOCIDADES.length;
    audio.playbackRate = audio.defaultPlaybackRate = VELOCIDADES[velocidad];
    pintarVelocidad();
  }

  function elegirIdioma(valor) {
    idioma = valor;
    guardarIdioma(valor);
    pintarIdioma();
    pintarSubtitulo(audio.currentTime || pendiente || 0, true);
  }

  /** Un link vencido o un corte: se pide otro link una sola vez y se retoma donde iba. */
  async function alFallar() {
    if (cerrado || !cargado) return;
    if (sinConexion()) { avisar(MSG_SIN_CONEXION); return; }
    if (reintentado) { avisar(MSG_ERROR); return; }
    reintentado = true;
    const donde = audio.currentTime || pendiente || 0;
    const seguia = !audio.paused;
    try {
      pendiente = donde;
      audio.src = await pedirUrl();
      if (seguia) reproducir(); else audio.load();
    } catch (e) {
      avisar(sinConexion(e) ? MSG_SIN_CONEXION : MSG_ERROR);
    }
  }

  // --- Media Session (pantalla bloqueada, auriculares) ---------------------------------------------------
  const sesionMedios = () => (typeof navigator !== "undefined" && "mediaSession" in navigator ? navigator.mediaSession : null);
  const ACCIONES = {
    play: () => reproducir(),
    pause: () => audio.pause(),
    seekbackward: (d) => saltar(-(d?.seekOffset || SALTO_S)),
    seekforward: (d) => saltar(d?.seekOffset || SALTO_S),
    seekto: (d) => irA(d?.seekTime),
  };

  function prepararSesionMedios() {
    const ms = sesionMedios();
    if (!ms) return;
    try {
      ms.metadata = new MediaMetadata({ title: titulo, artist: codigo ? `re:Invent · ${codigo}` : "re:Invent" });
    } catch { /* sin MediaMetadata: igual andan los botones */ }
    for (const [accion, fn] of Object.entries(ACCIONES)) {
      try { ms.setActionHandler(accion, fn); } catch { /* acción no soportada en este navegador */ }
    }
  }

  function posicionSesionMedios() {
    const ms = sesionMedios();
    if (!ms?.setPositionState || !Number.isFinite(audio.duration)) return;
    try {
      ms.setPositionState({ duration: audio.duration, playbackRate: audio.playbackRate, position: Math.min(audio.currentTime, audio.duration) });
    } catch { /* valores fuera de rango durante un salto: se corrige en el próximo timeupdate */ }
  }

  function soltarSesionMedios() {
    const ms = sesionMedios();
    if (!ms) return;
    for (const accion of Object.keys(ACCIONES)) {
      try { ms.setActionHandler(accion, null); } catch { /* idem */ }
    }
    try { ms.metadata = null; } catch { /* idem */ }
  }

  // --- eventos del <audio> ---------------------------------------------------------------------------------
  audio.addEventListener("loadedmetadata", () => {
    audio.playbackRate = VELOCIDADES[velocidad];
    if (pendiente != null) { audio.currentTime = Math.min(pendiente, total()); pendiente = null; }
    pintarTiempo();
  });
  audio.addEventListener("timeupdate", () => {
    pintarTiempo();
    pintarSubtitulo(audio.currentTime);
    posicionSesionMedios();
  });
  audio.addEventListener("play", () => { tocar.classList.toggle("is-destacado", false); pintarPlay(); prepararSesionMedios(); avisar(""); });
  audio.addEventListener("playing", () => { reintentado = false; });
  audio.addEventListener("pause", pintarPlay);
  audio.addEventListener("ended", pintarPlay);
  audio.addEventListener("error", () => void alFallar());

  el.irA = (segundos, opciones = {}) => irA(segundos, opciones);
  el.dispose = () => {
    cerrado = true;
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
    soltarSesionMedios();
  };

  pintarPlay();
  pintarVelocidad();
  pintarIdioma();
  pintarTiempo();
  pintarSubtitulo(inicio ?? 0);
  return el;
}
