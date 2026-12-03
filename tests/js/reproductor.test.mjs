// Reproductor de la grabación (node --test): qué bloque suena en cada segundo, qué dice el recuadro de subtítulos y
// los controles del componente.
import test from "node:test";
import assert from "node:assert/strict";

import { Nodo } from "./domMinimo.mjs";

globalThis.navigator ??= { onLine: true };
const { Reproductor, TRAMO_MAX, bloqueActual, duracionesDeTramos, textoSubtitulo, tramoEn, tramos, velocidadTexto } = await import("../../web/js/reproductor.js");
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
  for (const nombre of ["Escuchar", "Atrás 15 segundos", "Adelante 15 segundos", "Velocidad: 1x"]) {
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
    const escuchar = porEtiqueta(el, "Escuchar");
    const estado = porClase(el, "ra-rep-estado")[0];
    assert.equal(porEtiqueta(el, "Atrás 15 segundos").attrs.disabled, ""); // antes de cargar, a la vista pero apagados
    escuchar.on.click();
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(estado.textContent, "Preparando el audio…");
    await new Promise((r) => setTimeout(r, 2100)); // un sondeo
    assert.equal(audio.src, "/api/sessions/s1/audio.m4a?t=x");
    assert.equal(rechazos, 1);
    assert.equal(estado.textContent, "Tocá ▶ para escuchar.");
    assert.equal(porEtiqueta(el, "Atrás 15 segundos").disabled, false);
    assert.equal(escuchar.attrs["aria-label"], "Reproducir");
  } finally {
    Sessions.audioLink = original;
  }
});

test("antes de cargar el audio no marca ningún párrafo como el que suena", () => {
  const { avisos } = armar({ inicio: 16 });
  assert.deepEqual(avisos, []);
});

test("el tope de un tramo entra en 3 líneas del recuadro en 360 px (76 caracteres medidos)", () => {
  assert.ok(TRAMO_MAX <= 76);
});

test("tramos: un texto corto queda entero", () => {
  assert.deepEqual(tramos("Hola a todos."), ["Hola a todos."]);
  assert.deepEqual(tramos(""), []);
});

// Los dos casos que se vieron mal cortados en un Android de 360 px.
const REALES = [
  "Hoy muchas empresas usan Bedrock AgentCore para construir sus propios agentes de inteligencia artificial en producción. " +
    "Desde que lo lanzamos, vimos clientes de todos los tamaños que lo adoptan para automatizar procesos completos de punta a punta.",
  "Con Kiro mejoramos muchísimo la precisión de los agentes y el mantenimiento del código que escriben todos los días nuestros " +
    "equipos. Al ver su potencial, decidimos llevarlo a todos los equipos de desarrollo de la empresa.",
];
const DEBILES = ["y", "e", "o", "u", "ni", "que", "de", "del", "la", "el", "los", "las", "un", "una", "sus", "su", "a", "en",
  "con", "por", "para", "al", "lo", "se"];
const oracionesDe = (t) => t.split(/(?<=[.!?…])\s+/);

for (const [i, real] of REALES.entries()) {
  test(`tramos del caso real ${i + 1}: entran en el recuadro, sin palabra débil al final, sin mezclar oraciones ni huérfanos`, () => {
    const partes = tramos(real);
    assert.equal(partes.join(" "), real); // el texto no se toca
    for (const p of partes) {
      assert.ok(p.length <= TRAMO_MAX, `${p.length}: ${p}`);
      assert.ok(!DEBILES.includes(p.split(" ").at(-1).toLowerCase()), `termina en palabra débil: ${p}`);
      assert.equal(oracionesDe(p).length, 1, `mezcla oraciones: ${p}`);
    }
    for (const oracion of oracionesDe(real)) {
      const suyos = partes.filter((p) => oracion.includes(p));
      assert.equal(suyos.join(" "), oracion);
      if (suyos.length > 1) assert.ok(suyos.every((p) => p.length >= 25), suyos.join(" | "));
    }
  });
}

test("tramos: dos oraciones cortas no se juntan", () => {
  assert.deepEqual(tramos("Gracias. Nos vemos."), ["Gracias.", "Nos vemos."]);
});

test("tramos: una oración larga se parte parejo y prefiere cortar en la coma", () => {
  const oracion = "Cuando empezamos a trabajar con los equipos de datos de toda la empresa, entendimos que el problema " +
    "real no era la infraestructura sino la forma de organizar el trabajo diario.";
  const partes = tramos(oracion);
  assert.equal(partes.length, Math.ceil(oracion.length / TRAMO_MAX)); // 176 caracteres: 3 tramos
  assert.ok(partes[0].endsWith(","), partes.join(" | "));
  const largos = partes.map((p) => p.length);
  assert.ok(Math.max(...largos) - Math.min(...largos) < 30, largos.join(" "));
});

test("tramos: una oración sin puntuación se corta por palabras y no deja la palabra débil al final", () => {
  const sinPuntos = "vamos a ver como se conecta el agente con las herramientas de la empresa y con los datos que tiene " +
    "guardados en el lago de datos de cada area sin pasar por ningun servicio intermedio";
  const partes = tramos(sinPuntos);
  assert.equal(partes.join(" "), sinPuntos);
  assert.ok(partes.every((p) => p.length <= TRAMO_MAX && !DEBILES.includes(p.split(" ").at(-1))), partes.join(" | "));
});

test("tramos: una palabra enorme no se pierde", () => {
  const enorme = "x".repeat(100);
  assert.equal(tramos(`Mirá ${enorme} acá.`).join(" "), `Mirá ${enorme} acá.`);
});

const suma = (xs) => xs.reduce((a, b) => a + b, 0);
const cerca = (a, b) => Math.abs(a - b) < 1e-9;

test("duracionesDeTramos: proporcional al largo, entre 1,5 y 6 s, y cubre el bloque entero", () => {
  const d = duracionesDeTramos(["a".repeat(80), "b".repeat(10), "c".repeat(40)], 12);
  assert.ok(cerca(suma(d), 12));
  assert.ok(d.every((x) => x >= 1.5 - 1e-9 && x <= 6 + 1e-9), d.join(" "));
  assert.ok(cerca(d[1], 1.5)); // el corto sube al mínimo
  assert.ok(d[0] > d[2]);
});

test("duracionesDeTramos: un bloque más corto que N × 1,5 s se reparte proporcional", () => {
  const d = duracionesDeTramos(["a".repeat(80), "b".repeat(20)], 2);
  assert.ok(cerca(d[0], 1.6) && cerca(d[1], 0.4), d.join(" "));
});

test("duracionesDeTramos: si el bloque no permite el máximo, el sobrante va a los más largos", () => {
  const d = duracionesDeTramos(["a".repeat(80), "b".repeat(10), "c".repeat(40)], 15);
  assert.ok(cerca(suma(d), 15));
  assert.ok(cerca(d[1], 1.5));
  assert.ok(d[0] > 6 && d[2] > 6, d.join(" "));
});

test("tramoEn sigue las duraciones con mínimo y máximo", () => {
  const partes = ["a".repeat(80), "b".repeat(10), "c".repeat(40)];
  const [d0, d1] = duracionesDeTramos(partes, 12);
  assert.equal(tramoEn(partes, 100, 112, 100), 0);
  assert.equal(tramoEn(partes, 100, 112, 100 + d0 - 0.01), 0);
  assert.equal(tramoEn(partes, 100, 112, 100 + d0 + 0.01), 1);
  assert.equal(tramoEn(partes, 100, 112, 100 + d0 + d1 + 0.01), 2);
  assert.equal(tramoEn(partes, 100, 112, 500), 2);
  assert.equal(tramoEn(["x"], 0, 10, 5), 0);
});
