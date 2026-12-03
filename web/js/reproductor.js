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
const SONDEO_MS = 2000;
const SONDEO_TOPE_MS = 3 * 60 * 1000;
const SIN_AUDIO = "— sin audio —";
const TRAMO_MAX = 110; // caracteres por pantalla del recuadro: unas 3 líneas en un teléfono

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

/** Corta `texto` en tramos de hasta `max` caracteres: primero por oración, después por coma o punto y coma y, si
 * igual no entra, por palabras. Así cada pantalla del recuadro se lee entera en vez de quedar cortada. */
export function tramos(texto, max = TRAMO_MAX) {
  const limpio = String(texto || "").replace(/\s+/g, " ").trim();
  if (!limpio) return [];
  const partir = (t, corte) => t.split(corte).map((x) => x.trim()).filter(Boolean);
  const porPalabras = (t) => {
    const out = [];
    let linea = "";
    for (const w of t.split(" ")) {
      if (linea && linea.length + 1 + w.length > max) { out.push(linea); linea = w; } else linea = linea ? `${linea} ${w}` : w;
    }
    if (linea) out.push(linea);
    return out;
  };
  const piezas = partir(limpio, /(?<=[.!?…])\s+/).flatMap((o) => (o.length <= max ? [o] : partir(o, /(?<=[,;:])\s+/)))
    .flatMap((o) => (o.length <= max ? [o] : porPalabras(o)));
  // Junta piezas cortas vecinas mientras entren en una pantalla.
  return piezas.reduce((acc, p) => {
    const ultima = acc.at(-1);
    if (ultima !== undefined && ultima.length + 1 + p.length <= max) return [...acc.slice(0, -1), `${ultima} ${p}`];
    return [...acc, p];
  }, []);
}

/** El tramo de `partes` que suena en `t` dentro del bloque: el tiempo del bloque se reparte según el largo de cada uno. */
export function tramoEn(partes, inicio, fin, t) {
  if (partes.length <= 1) return 0;
  const total = partes.reduce((n, p) => n + p.length, 0);
  const dur = Math.max(fin - inicio, 0.001);
  const avance = Math.min(Math.max((t - inicio) / dur, 0), 1) * total;
  let acum = 0;
  for (let i = 0; i < partes.length; i++) {
    acum += partes[i].length;
    if (avance < acum) return i;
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
  const etiqueta = h("span", {}, "Escuchar");
  const escuchar = h("button", { type: "button", class: "ra-btn ra-btn-primary ra-rep-escuchar", onclick: () => void cargar(true) },
    icon("reproducir", 20), etiqueta);
  const tocar = h("button", { type: "button", class: "ra-rep-play", onclick: () => (audio.paused ? reproducir() : audio.pause()) });
  const vel = h("button", { type: "button", class: "ra-rep-vel", onclick: cambiarVelocidad });
  const barra = h("input", { type: "range", class: "ra-rep-barra", min: "0", max: "0", step: "1", value: "0", "aria-label": "Posición",
    oninput: () => { arrastrando = true; tiempo.textContent = `${clock(Number(barra.value))} / ${clock(total())}`; },
    onchange: () => { arrastrando = false; irA(Number(barra.value)); } });
  const tiempo = h("span", { class: "ra-mono ra-rep-tiempo" });
  const controles = h("div", { class: "ra-rep-controles", hidden: true },
    h("div", { class: "ra-rep-botones" },
      h("button", { type: "button", class: "ra-rep-salto", "aria-label": "Atrás 15 segundos", onclick: () => saltar(-SALTO_S) }, icon("atras15", 28)),
      tocar,
      h("button", { type: "button", class: "ra-rep-salto", "aria-label": "Adelante 15 segundos", onclick: () => saltar(SALTO_S) }, icon("adelante15", 28)),
      vel),
    h("div", { class: "ra-rep-linea" }, barra, tiempo));
  const texto = h("p", { class: "ra-rep-texto" });
  const recuadro = h("div", { class: "ra-rep-sub", "aria-live": "polite" }, texto);
  const opciones = IDIOMAS.map(([valor, nombre]) => h("button", { type: "button", class: "ra-chip", "data-idioma": valor,
    onclick: () => elegirIdioma(valor) }, nombre));
  const selector = h("div", { class: "ra-rep-idioma", role: "group", "aria-label": "Subtítulos" },
    h("span", { class: "caption" }, "Subtítulos:"), opciones);
  const el = h("section", { class: "ra-rep", "aria-label": "Escuchar la grabación" }, escuchar, controles, recuadro, selector, estado, audio);

  // --- pintar ---------------------------------------------------------------------------------------------
  function pintarPlay() {
    const sonando = audio.paused === false;
    tocar.replaceChildren(icon(sonando ? "pausa" : "reproducir", 32));
    tocar.setAttribute("aria-label", sonando ? "Pausar" : "Reproducir");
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
    tiempo.textContent = `${clock(audio.currentTime)} / ${clock(total())}`;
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
    texto.replaceChildren(partes[n] || "", original ? h("span", { class: "ra-rep-original" }, " (original)") : "");
    texto.lang = b && (idioma === "en" || !b.es) ? "en" : "es";
  }

  function pintarIdioma() {
    for (const b of opciones) {
      const on = b.getAttribute("data-idioma") === idioma;
      b.className = on ? "ra-chip ra-chip-on" : "ra-chip";
      b.setAttribute("aria-pressed", String(on));
    }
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
      etiqueta.textContent = PREPARANDO;
      await esperar(SONDEO_MS);
    }
  }

  async function cargar(reproducirAlCargar) {
    escuchar.disabled = true;
    etiqueta.textContent = "Cargando…";
    avisar("");
    try {
      audio.src = await pedirUrl();
      if (cerrado) return;
      cargado = true;
      reintentado = false;
      escuchar.hidden = true;
      controles.hidden = false;
      if (reproducirAlCargar) reproducir(); else audio.load();
    } catch (e) {
      if (!cerrado) avisar(sinConexion(e) ? MSG_SIN_CONEXION : MSG_ERROR);
    } finally {
      escuchar.disabled = false;
      etiqueta.textContent = "Escuchar";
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
