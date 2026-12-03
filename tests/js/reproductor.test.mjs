// Reproductor de la grabación (node --test): qué bloque suena en cada segundo, qué dice el recuadro de subtítulos y
// los controles del componente.
import test from "node:test";
import assert from "node:assert/strict";

import { Nodo } from "./domMinimo.mjs";

globalThis.navigator ??= { onLine: true };
const { Reproductor, bloqueActual, textoSubtitulo, tramoEn, tramos, velocidadTexto } = await import("../../web/js/reproductor.js");
const { Sessions } = await import("../../web/js/api.js");

const todos = (n) => (typeof n === "string" ? [] : [n, ...n.children.flatMap(todos)]);
const porClase = (raiz, clase) => todos(raiz).filter((n) => n instanceof Nodo && n.className.split(" ").includes(clase));
const porEtiqueta = (raiz, etiqueta) => todos(raiz).find((n) => n.attrs?.["aria-label"] === etiqueta);

const BLOQUES = [
  { idx: 0, start_s: 0, end_s: 14.5, en: "Hello", es: "Hola" },
  { idx: 1, start_s: 15, end_s: 29, en: "Welcome", es: "Bienvenidos" },
  { idx: 2, start_s: 60, end_s: 74, en: "Thanks", es: null },
];

test("sin bloques no hay bloque actual", () => {
  assert.equal(bloqueActual([], 10), null);
  assert.equal(bloqueActual(undefined, 10), null);
});

test("antes del primer bloque no hay bloque actual", () => {
  assert.equal(bloqueActual([{ start_s: 5, end_s: 19, en: "x" }], 4.9), null);
});

test("en el borde exacto de start_s ya suena ese bloque", () => {
  assert.equal(bloqueActual(BLOQUES, 0).idx, 0);
  assert.equal(bloqueActual(BLOQUES, 15).idx, 1);
  assert.equal(bloqueActual(BLOQUES, 14.99).idx, 0);
});

test("el último bloque, hasta su fin más el margen", () => {
  assert.equal(bloqueActual(BLOQUES, 70).idx, 2);
  assert.equal(bloqueActual(BLOQUES, 76).idx, 2);
  assert.equal(bloqueActual(BLOQUES, 76.5), null);
});

test("en un hueco de más de 2 s después del fin no hay bloque", () => {
  assert.equal(bloqueActual(BLOQUES, 30.5).idx, 1);
  assert.equal(bloqueActual(BLOQUES, 40), null);
});

test("el recuadro muestra el castellano, el inglés si se elige y el original si falta la traducción", () => {
  assert.deepEqual(textoSubtitulo(BLOQUES[0], "es"), { texto: "Hola", original: false });
  assert.deepEqual(textoSubtitulo(BLOQUES[0], "en"), { texto: "Hello", original: false });
  assert.deepEqual(textoSubtitulo(BLOQUES[2], "es"), { texto: "Thanks", original: true });
  assert.deepEqual(textoSubtitulo(null, "es"), { texto: "— sin audio —", original: false });
});

test("la velocidad se escribe con coma", () => {
  assert.deepEqual([1, 1.25, 1.5, 2].map(velocidadTexto), ["1x", "1,25x", "1,5x", "2x"]);
});

// --- el componente -----------------------------------------------------------------------------------------

function armar(extra = {}) {
  const avisos = [];
  const el = Reproductor({ sid: "s1", blocks: BLOQUES, titulo: "Charla", codigo: "ARC407", onBloque: (s) => avisos.push(s), ...extra });
  return { el, avisos, recuadro: porClase(el, "ra-rep-sub")[0] };
}

test("los controles tienen nombres accesibles en castellano", () => {
  const { el, recuadro } = armar();
  for (const nombre of ["Reproducir", "Atrás 15 segundos", "Adelante 15 segundos", "Velocidad: 1x"]) {
    assert.ok(porEtiqueta(el, nombre), `falta «${nombre}»`);
  }
  assert.equal(recuadro.attrs["aria-live"], "polite");
});

test("la velocidad rota 1x, 1,25x, 1,5x, 2x y vuelve a 1x", () => {
  const { el } = armar();
  const audio = todos(el).find((n) => n.tag === "audio");
  const boton = porEtiqueta(el, "Velocidad: 1x");
  const vistas = [1, 2, 3, 4].map(() => { boton.on.click(); return [boton.attrs["aria-label"], audio.playbackRate]; });
  assert.deepEqual(vistas, [["Velocidad: 1,25x", 1.25], ["Velocidad: 1,5x", 1.5], ["Velocidad: 2x", 2], ["Velocidad: 1x", 1]]);
});

test("el recuadro arranca en el bloque de inicio y cambia de idioma con el selector", () => {
  const { el, recuadro } = armar({ inicio: 16 });
  assert.equal(recuadro.textContent, "Bienvenidos");
  todos(el).find((n) => n.attrs?.["data-idioma"] === "en").on.click();
  assert.equal(recuadro.textContent, "Welcome");
});

test("Escuchar espera mientras el servidor prepara el audio y, si iOS rechaza el play, pide tocar ▶", async () => {
  const respuestas = [{ preparando: true }, { url: "/api/sessions/s1/audio.m4a?t=x" }];
  const original = Sessions.audioLink;
  Sessions.audioLink = async () => respuestas.shift();
  try {
    const { el } = armar();
    const audio = todos(el).find((n) => n.tag === "audio");
    let rechazos = 0;
    audio.play = () => { rechazos += 1; return Promise.reject(Object.assign(new Error("sin gesto"), { name: "NotAllowedError" })); };
    const escuchar = porClase(el, "ra-rep-escuchar")[0];
    escuchar.on.click();
    await new Promise((r) => setTimeout(r, 0));
    assert.match(escuchar.textContent, /Preparando el audio/);
    await new Promise((r) => setTimeout(r, 2100)); // un sondeo
    assert.equal(audio.src, "/api/sessions/s1/audio.m4a?t=x");
    assert.equal(rechazos, 1);
    assert.equal(porClase(el, "ra-rep-estado")[0].textContent, "Tocá ▶ para escuchar.");
    assert.equal(porClase(el, "ra-rep-controles")[0].hidden, false);
  } finally {
    Sessions.audioLink = original;
  }
});

test("antes de cargar el audio no marca ningún párrafo como el que suena", () => {
  const { avisos } = armar({ inicio: 16 });
  assert.deepEqual(avisos, []);
});

test("tramos: un texto corto queda entero", () => {
  assert.deepEqual(tramos("Hola a todos."), ["Hola a todos."]);
  assert.deepEqual(tramos(""), []);
});

test("tramos: un bloque largo se corta por oración y ningún tramo pasa del máximo", () => {
  const largo = "Hoy anunciamos un servicio nuevo para agentes. Corre en cualquier región, escala solo y se integra con Bedrock, " +
    "con S3 y con Lambda sin configurar nada. Está disponible desde hoy en vista previa para todos los clientes.";
  const partes = tramos(largo);
  assert.ok(partes.length > 1);
  assert.ok(partes.every((p) => p.length <= 110), partes.join(" | "));
  assert.equal(partes.join(" "), largo);
});

test("tramos: una oración sin puntuación se corta por palabras", () => {
  const sinPuntos = Array.from({ length: 60 }, (_, i) => `palabra${i}`).join(" ");
  const partes = tramos(sinPuntos, 50);
  assert.ok(partes.every((p) => p.length <= 50));
  assert.equal(partes.join(" "), sinPuntos);
});

test("tramoEn reparte el tiempo del bloque según el largo de cada tramo", () => {
  const partes = ["a".repeat(30), "b".repeat(10)];
  assert.equal(tramoEn(partes, 0, 40, 0), 0);
  assert.equal(tramoEn(partes, 0, 40, 29), 0);
  assert.equal(tramoEn(partes, 0, 40, 31), 1);
  assert.equal(tramoEn(partes, 0, 40, 99), 1);
  assert.equal(tramoEn(["x"], 0, 10, 5), 0);
});
