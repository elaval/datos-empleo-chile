/* Valida las láminas de una página de reporte: mide la geometría en vez de mirarla.
 *
 *   node scripts/validar_laminas.mjs <pagina.html> [--vendor <dir>] [--max-x 280]
 *
 * Hermano de validar_conocimiento.py: aquél comprueba que las CIFRAS sean ciertas,
 * éste que la lámina no mienta al dibujarlas. Una etiqueta que se sale del lienzo,
 * dos ticks que dicen el mismo año o un valor estampado dos veces son defectos que
 * no aparecen en ningún JSON y que a ojo se pasan por alto con facilidad —en la
 * sesión que originó este script se pasaron por alto tres veces seguidas—.
 *
 * ──────────────────────────────────────────────────────────────────────────────
 * POR QUÉ CADA DETALLE DE LA MEDICIÓN ES COMO ES
 *
 * jsdom no tiene motor de layout: `getBBox` devuelve ceros. El ancho del texto se
 * estima con las mismas constantes con que la página reserva espacio, y acertarlas
 * es lo que separa un chequeo útil de uno que miente en los dos sentidos. Las
 * cuatro que costaron encontrar, cada una tras un defecto real que se escapó:
 *
 *   1. EL PESO MANDA EN EL ANCHO. 7,6 px por carácter en negrita —las cifras
 *      dentro del gráfico, que van en 600— y 7,05 en peso normal, que es como
 *      Plot pinta las etiquetas de eje. Usar 7,6 para todo marcaba desbordes
 *      inexistentes en cada etiqueta de banda larga.
 *
 *   2. EL ANCLAJE NO ESTÁ EN LOS ATRIBUTOS. Plot deja `text-anchor` en su CSS
 *      para el eje x (middle) y como atributo del <g> para el eje y (end).
 *      Leerlo del elemento equivocado comprueba el lado contrario del texto.
 *
 *   3. EL `font-size` DEL SVG ES UNA TRAMPA. El elemento trae font-size="10"
 *      como ATRIBUTO y font-size:14.5px en el style inline. Gana el style, así
 *      que el eje se pinta a 14,5 y no a 10.
 *
 *   4. PLOT NO CENTRA EL TEXTO MULTILÍNEA. La primera línea queda en el ancla y
 *      cada siguiente baja 1,25em en su propio <tspan>. Modelarlo como una línea
 *      da una caja de la mitad del alto real, y por ahí se coló un solape entre
 *      dos rótulos de varias líneas que estuvo publicado sin que nadie lo viera.
 *
 * ──────────────────────────────────────────────────────────────────────────────
 * CÓMO SE AGREGA UNA COMPROBACIÓN
 *
 * Probándola EN NEGATIVO. Una comprobación que nunca se vio fallar no es una
 * comprobación: es una línea que da tranquilidad. El procedimiento que encontró
 * los defectos de este script fue siempre el mismo — romper el gráfico a
 * propósito (encoger un margen, devolver un filtro malo, volver a los ticks
 * fraccionarios), confirmar que la comprobación dispara y nombra el defecto, y
 * recién entonces restaurar. Dos veces una comprobación recién escrita NO cazó
 * lo que decía cazar, y sin la prueba en negativo habría quedado ahí, inútil.
 *
 * Dependencia: jsdom. No es del proyecto; se busca en el repo y en el home.
 */
import { createRequire } from "node:module";
import { readFileSync, existsSync } from "node:fs";
import { resolve, dirname, join } from "node:path";
import { pathToFileURL } from "node:url";

const args = process.argv.slice(2);
const opcion = (nombre, def = null) => {
  const i = args.indexOf(nombre);
  return i >= 0 && args[i + 1] ? args[i + 1] : def;
};
const ruta = args.find((a) => !a.startsWith("--") && args[args.indexOf(a) - 1] !== "--vendor"
                              && args[args.indexOf(a) - 1] !== "--max-x");
if (!ruta) {
  console.error("uso: node scripts/validar_laminas.mjs <pagina.html> "
              + "[--vendor <dir>] [--max-x 280]");
  process.exit(2);
}
const VENDOR = opcion("--vendor");
const MAX_X = parseInt(opcion("--max-x", "280"), 10);

let JSDOM, VirtualConsole;
for (const base of [import.meta.url,
                    pathToFileURL(join(process.env.HOME ?? "/", "package.json")).href]) {
  try { ({ JSDOM, VirtualConsole } = createRequire(base)("jsdom")); break; } catch { /* sigue */ }
}
if (!JSDOM) {
  console.error("Falta jsdom. Instálalo con `npm i jsdom` en el repo o en el home.");
  process.exit(2);
}

/* Si se pasa --vendor, las etiquetas de d3 y Plot apuntan ahí y la medición no
   depende de la red; si no, se dejan las del CDN y jsdom las descarga. */
let html = readFileSync(resolve(ruta), "utf-8");
let fuenteLibs = "CDN";
if (VENDOR) {
  const d3 = resolve(VENDOR, "d3.min.js"), plot = resolve(VENDOR, "plot.umd.min.js");
  if (!existsSync(d3) || !existsSync(plot)) {
    console.error(`En ${VENDOR} faltan d3.min.js o plot.umd.min.js.`);
    process.exit(2);
  }
  html = html
    .replace(/https:\/\/cdn\.jsdelivr\.net\/npm\/d3@[\d.]+\/dist\/d3\.min\.js/g, d3)
    .replace(/https:\/\/cdn\.jsdelivr\.net\/npm\/@observablehq\/plot@[\d.]+\/dist\/plot\.umd\.min\.js/g,
             plot);
  fuenteLibs = VENDOR;
}

const errores = [];
const vc = new VirtualConsole();
vc.on("jsdomError", (e) => errores.push(e.message.split("\n")[0]));
vc.on("error", (m) => errores.push(String(m)));
const dom = new JSDOM(html, { runScripts: "dangerously", resources: "usable",
  virtualConsole: vc, url: pathToFileURL(dirname(resolve(ruta)) + "/").href });
await new Promise((r) => dom.window.addEventListener("load", r));
const doc = dom.window.document;

const CHAR_NORMAL = 7.05, CHAR_NEGRITA = 7.6, BASE = 14.5;

const trad = (n) => {                       // translate del elemento, (0,0) si no tiene
  const t = n.getAttribute?.("transform");
  const m = t && t.match(/translate\(\s*([-\d.]+)\s*(?:[, ]\s*([-\d.]+))?\s*\)/);
  return m ? [parseFloat(m[1]), parseFloat(m[2] ?? 0)] : [0, 0];
};
const acumulado = (el, svg) => {            // suma los translate de toda la cadena
  let x = 0, y = 0;
  for (let n = el; n && n !== svg; n = n.parentElement) { const [a, b] = trad(n); x += a; y += b; }
  return [x, y];
};
const heredado = (el, svg, attr) => {
  for (let n = el; n && n !== svg.parentElement; n = n.parentElement) {
    const v = n.getAttribute?.(attr); if (v != null) return v;
  }
  return null;
};
const anclaje = (t, svg) => {               // ver nota 2 de la cabecera
  const expl = heredado(t, svg, "text-anchor"); if (expl) return expl;
  const al = t.closest("g[aria-label]")?.getAttribute("aria-label") ?? "";
  if (al.startsWith("x-axis")) return "middle";
  if (al.startsWith("y-axis")) return "end";
  return "start";
};
const lineasDe = (t) => {
  const tsp = [...t.querySelectorAll("tspan")];
  return tsp.length ? tsp.map((s) => (s.textContent || "").trim())
                    : (t.textContent || "").trim().split("\n");
};
const metricas = (t, svg) => {
  const fs = parseFloat(heredado(t, svg, "font-size")) || BASE;
  const px = fs > 20 ? BASE : fs;           // ver nota 3: el atributo 10 no manda
  const peso = parseFloat(heredado(t, svg, "font-weight")) || 400;
  const lineas = lineasDe(t);
  const w = Math.max(...lineas.map((l) => l.length))
          * (peso >= 600 ? CHAR_NEGRITA : CHAR_NORMAL);
  const [ax, ay] = acumulado(t, svg);
  const x = ax + (parseFloat(t.getAttribute("x")) || 0) + (parseFloat(t.getAttribute("dx")) || 0);
  const y = ay + (parseFloat(t.getAttribute("y")) || 0) + (parseFloat(t.getAttribute("dy")) || 0);
  const an = anclaje(t, svg);
  const x0 = an === "end" ? x - w : an === "middle" ? x - w / 2 : x;
  return { txt: (t.textContent || "").trim(), x, y, w, px, an, peso,
           nLineas: lineas.length, x0, x1: x0 + w,
           // ver nota 4: las líneas siguientes BAJAN, no se centran
           y0: y - px * 0.78, y1: y + px * 0.26 + (lineas.length - 1) * px * 1.25 };
};
const choca = (a, b) => a.x0 < b.x1 && a.x1 > b.x0 && a.y0 < b.y1 && a.y1 > b.y0;

let ok = 0;
const fallas = [];
const falla = (m) => fallas.push(m);

let svgs = [...doc.querySelectorAll(".lienzo svg")];
if (!svgs.length) svgs = [...doc.querySelectorAll("svg")];

console.log(`página   ${ruta}`);
console.log(`láminas  ${svgs.length}  ·  librerías desde ${fuenteLibs}`);
console.log(`errores de script: ${errores.length ? errores.join(" | ") : "ninguno"}`);
if (errores.length) falla(`la página lanzó ${errores.length} error(es) de script`);
if (!svgs.length) falla("la página no dibujó ninguna lámina");

svgs.forEach((svg, i) => {
  const W = +svg.getAttribute("width"), H = +svg.getAttribute("height");
  const titulo = (svg.closest(".lienzo")?.previousElementSibling?.previousElementSibling
                  ?.textContent ?? `lámina ${i + 1}`).trim().slice(0, 42);
  const textos = [...svg.querySelectorAll("text")].filter((t) => (t.textContent || "").trim());
  const m = textos.map((t) => metricas(t, svg));

  // 1 · ninguna etiqueta se sale del lienzo, ni a los lados ni arriba o abajo
  m.forEach((a) => {
    if (a.x0 < -0.5 || a.x1 > W + 0.5)
      falla(`«${titulo}» · «${a.txt.slice(0, 26)}» [${a.x0.toFixed(0)}; ${a.x1.toFixed(0)}] `
          + `sale de [0; ${W}]  (anclaje ${a.an}, ${a.peso >= 600 ? "negrita" : "normal"})`);
    else ok++;
    if (a.y0 > H + 0.5 || a.y1 < -0.5)
      falla(`«${titulo}» · «${a.txt.slice(0, 26)}» en y=${a.y.toFixed(0)} sale de [0; ${H}]`);
    else ok++;
  });

  // 2 · el mismo texto dos veces a menos de 20 px es el mismo punto dibujado dos
  // veces. Con tolerancia y no por posición exacta: Plot mete dx/dy en el
  // transform, así que dos marks del mismo dato caen cerca pero nunca en el mismo
  // píxel, y una comparación exacta deja pasar justo el caso que importa.
  m.forEach((a, k) => m.slice(k + 1).forEach((b) => {
    const d = Math.hypot(a.x - b.x, a.y - b.y);
    if (a.txt === b.txt && d < 20)
      falla(`«${titulo}» · «${a.txt.slice(0, 20)}» dibujado dos veces a ${d.toFixed(0)} px `
          + `de sí mismo`);
    else ok++;
  }));

  // 3 · ningún eje con la misma etiqueta dos veces seguidas: pasa cuando el
  // dominio es decimal y el formato redondea dos ticks vecinos al mismo valor
  ["x", "y"].forEach((eje) => {
    const g = svg.querySelector(`g[aria-label="${eje}-axis tick label"]`);
    if (!g) return;
    const et = [...g.querySelectorAll("text")].map((t) => (t.textContent || "").trim());
    const rep = et.filter((v, k) => k && v === et[k - 1]);
    if (rep.length)
      falla(`«${titulo}» · eje ${eje} repite ${rep.length} etiqueta(s): `
          + `${[...new Set(rep)].join(", ")}  (${et.join(" ")})`);
    else ok++;
  });

  // 4 · ninguna anotación pisa una etiqueta de eje, ni a otra anotación. Lo
  // segundo faltaba y por eso pasaron desapercibidas unas etiquetas encimadas.
  const esEje = (t) => t.closest('g[aria-label$="tick label"]');
  const esAnot = (t) => !t.closest('g[aria-label*="tick"]') && !t.closest('g[aria-label*="axis"]');
  const ejes = textos.filter(esEje).map((t) => metricas(t, svg));
  const anot = textos.filter(esAnot).map((t) => metricas(t, svg));
  anot.forEach((a) => ejes.forEach((e) => {
    if (choca(a, e)) falla(`«${titulo}» · «${a.txt.slice(0, 22)}» pisa la etiqueta de eje `
                         + `«${e.txt}»`);
    else ok++;
  }));
  anot.forEach((a, k) => anot.slice(k + 1).forEach((b) => {
    if (choca(a, b)) falla(`«${titulo}» · «${a.txt.slice(0, 18)}» y «${b.txt.slice(0, 18)}» `
                         + `se pisan entre sí`);
    else ok++;
  }));
});

/* 5 · si la página lleva contadores de X, que ninguno pase del límite. El conteo
   lo hace la página; aquí solo se lee, porque los símbolos fuera de los rangos
   básicos pesan dos y esa cuenta ya está resuelta allá. */
const contadores = [...doc.querySelectorAll(".contador")];
if (contadores.length) {
  console.log(`\nconteo de X por mensaje (límite ${MAX_X}):`);
  contadores.forEach((c, i) => {
    const n = parseInt(c.textContent, 10);
    console.log(`  ${String(i + 1).padStart(2)}  ${String(n).padStart(3)}/${MAX_X}`
              + `${n > MAX_X ? "   ← PASADO" : ""}`);
    if (n > MAX_X) falla(`el mensaje ${i + 1} tiene ${n} caracteres de X`); else ok++;
  });
}

/* 6 · ninguna cifra sin interpolar. Se miran solo las hojas del DOM y se excluye
   el <script>, cuyo código fuente cuenta como texto del body y trae «label: null»
   de las recetas de Plot. */
const visible = [...doc.body.querySelectorAll("*")]
  .filter((e) => e.tagName !== "SCRIPT" && !e.querySelector("*"))
  .map((e) => e.textContent).join(" ");
["undefined", "NaN", "__DATOS__", "null"].forEach((marca) => {
  const n = (visible.match(new RegExp(marca, "g")) || []).length;
  if (n) falla(`aparece «${marca}» ${n} veces en el texto visible`); else ok++;
});

console.log(`\n${"—".repeat(62)}`);
if (fallas.length) {
  console.log(`  ${ok} comprobaciones OK · ${fallas.length} FALLAN\n`);
  fallas.slice(0, 30).forEach((f) => console.log("  ✗ " + f));
  if (fallas.length > 30) console.log(`  … y ${fallas.length - 30} más`);
} else {
  console.log(`✓ ${ok} comprobaciones OK — ninguna etiqueta se sale, se repite ni se pisa.`);
}
console.log("—".repeat(62));
process.exit(fallas.length ? 1 : 0);
