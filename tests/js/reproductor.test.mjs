// Reproductor de la grabación (node --test): qué bloque suena en cada segundo y qué dice el recuadro de subtítulos.
import test from "node:test";
import assert from "node:assert/strict";

const { bloqueActual, textoSubtitulo, velocidadTexto } = await import("../../web/js/reproductor.js");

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
