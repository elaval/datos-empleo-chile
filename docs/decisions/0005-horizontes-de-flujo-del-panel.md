# ADR-0005 — Un horizonte de flujo nuevo entra como clave hermana, y lo que el panel no permite se publica

- **Estado:** Aceptada
- **Fecha:** 2026-11-28
- **Ámbito:** `conocimiento/evidencia/flujos.json` + `conocimiento/indicadores.json` +
  `conocimiento/metodologia.md` + `scripts/generar_conocimiento.py`
- **Decide sobre:** cómo se agrega un horizonte temporal nuevo a los flujos de personas sin
  romper a los consumidores del que ya existía, y qué hace la capa con una pregunta que el
  diseño de la muestra no puede responder.

---

## Contexto

La capa publicaba un solo horizonte de flujos: la misma persona **doce meses** después,
enlazada por `idrph`. Con el release `2026-09-aso` llegó la pregunta que un boletín de empleo
genera todos los meses, esta vez a propósito de declaraciones parlamentarias sobre el alza de
ocupados: *¿se puede desglosar por categoría, nivel educativo y tipo de contrato quiénes son
«los empleos nuevos» del último mes?*

La capa no tenía con qué, y el motivo no era una carencia propia. Medido sobre los microdatos
—reenlace de la misma `idrph` de 15 años o más— el panel rotativo de la ENE resultó ser
**seis entrevistas cada tres meses, quince meses de recorrido**:

| desfase | 1 mes | 2 meses | 3 meses | 6 meses | 9 meses | 12 meses | 15 meses | 18 meses |
|---|---|---|---|---|---|---|---|---|
| reenlace | **0,0 %** | **0,0 %** | 67,6 % | 50,7 % | 36,6 % | 23,9 % | 11,8 % | **0,0 %** |

(Medido sobre las entrevistas de 2022 a 2026. El campo que la evidencia recomputa en cada
release cubre los desfases de 1 a 5 meses sobre todos los años del par, y ahí el de tres meses
da 74,5 % y los de 4 y 5 dan cero: son ventanas distintas y no se mezclan en una misma fila.)

Los ceros no son datos faltantes: **nadie es entrevistado dos veces con uno o dos meses de
diferencia**, y solo reenlaza en múltiplos de tres. La variación de ocupados entre dos
trimestres móviles vecinos —que además comparten dos de sus tres meses— no se puede abrir en
entradas y salidas con esta encuesta. Ninguna.

Había además una trampa previa, que es la que convierte la pregunta en algo peor que
imposible: **aparecer en varios trimestres móviles no es ser entrevistado varias veces**. Una
entrevista de septiembre entra en jul-sep, ago-oct y sep-nov. Medido entre 2023 y 2026, de
1.500.198 entrevistas distintas, 1.436.530 aparecen en exactamente tres trimestres móviles.
Enlazar por trimestre en vez de por (`idrph`, mes de entrevista) convierte una observación en
tres y produce un flujo que parece plausible y no existe.

Lo que el panel **sí** permitía, y la capa no estaba usando, es el desfase de **tres meses**:
57.872 personas enlazadas contra 20.624 del par anual, con permanencia de 70,0 % contra
25,8 %. La pregunta de diseño era dónde ponerlo.

### Quién consume el bloque que ya existía

Dos consumidores, y los dos importaban para la decisión:

1. **El servicio MCP**, que lee la evidencia en vivo desde `raw.githubusercontent`. Su
   herramienta `flujos_de_personas` **no es un paso directo del archivo**: es una proyección
   curada —omite `corte_por_edad`, que sí está en el JSON, y devuelve solo el último par en
   vez de los dieciséis—. Comprobado llamándola, no supuesto.
2. **El validador**, que recorre `fl["pares"]` y lee `par["desde"]` / `par["hasta"]`.

Una reestructuración en `horizontes.{doce_meses, tres_meses}` habría roto a los dos a la vez,
y el primero vive en otro repositorio.

## Decisión

### 1. Un horizonte nuevo entra como clave hermana, no como reestructuración

El bloque va en `flujos.json` → `tres_meses`, y el par anual queda **byte-idéntico**
(comprobado clave por clave contra `HEAD` antes de comitear). Un cambio aditivo no rompe a un
consumidor que no lo conoce: lo ignora. Una reestructuración, sí.

Esto es el principio de **contrato vs. juicio** aplicado a un archivo de evidencia: el
esquema que otros leen es contrato y se protege; lo que se agrega encima es juicio y puede
crecer. Y es la razón por la que la simetría estética pierde: `tres_meses` usa
`periodo_base` donde el par anual usa `ano_base`, y eso queda feo a propósito.

### 2. Lo que el diseño de la muestra no permite se publica como evidencia

La capa no se queda callada ante la pregunta imposible ni la responde de memoria cada vez.
Lo publica en tres lugares, para que llegue por donde se entre:

- `tres_meses.por_que_no_hay_flujo_mes_a_mes`, con la cifra medida;
- el caveat `horizonte-de-tres-meses-no-de-uno`, glosado en `hallazgos.json`;
- `metodologia.md` §3-quater-bis y la sección 6 (límites de interpretación).

Es la regla de **evidencia ≠ hallazgo** en su parte menos cómoda: ante lo no derivable, decir
«no derivable» **y por qué**, en vez de ofrecer una aproximación plausible. Un flujo mensual
construido con los trimestres móviles solapados habría dado una matriz con la forma correcta
y ningún significado.

### 3. La cadencia del panel se recomputa, no se transcribe

El reenlace por desfase se calcula en cada release, sobre los seis meses de entrevista
contiguos que cubren el par (`tres_meses.reenlace_por_desfase`), y el validador exige **cero
en los desfases que no son múltiplo de tres**.

La primera versión del bloque llevaba la tabla de arriba escrita a mano en el JSON. Está mal
por la misma razón por la que un extremo no se hereda (ADR-0003): **el panel es un hecho del
operativo del INE, no una constante**. Si el instituto cambia la cadencia, una tabla
transcrita sigue ahí, plausible y falsa, y encima sostiene la afirmación de que no hay flujo
mensual. Al recomputarla aparecieron de paso los ceros en los desfases 4 y 5, que la versión
transcrita no tenía.

### 4. La composición de los entrantes se publica siempre contra la de los que ya estaban

`quienes_entran_al_empleo` nunca va sola: cada cifra viaja con la misma cifra de quienes
siguen ocupados. Que los entrantes sean 59,5 % informales no dice nada hasta ponerlo al lado
del 22,8 % de los que ya estaban. Una composición de entrantes aislada invita exactamente a
la lectura que no se sostiene.

### 5. El saldo de la submuestra pone a escala el neto, y no hace nada más

El flujo bruto a tres meses ronda el **11 % del stock ocupado en cada dirección**, contra un
neto de décimas. Esa proporción se publica porque muestra de qué está hecha la variación
agregada. Pero la submuestra enlazada no es representativa y `fact_cal` es transversal: el
saldo **no reemplaza a la variación agregada ni la contradice**, y así va declarado.

## Consecuencias

**Positivas**

- La pregunta más frecuente sobre un release —quiénes son los empleos nuevos— pasa de
  contestarse de memoria a tener una respuesta en la evidencia, con su cifra y su motivo.
- El corte por edad deja de ser ilegible: los desocupados de 15 a 24, que a doce meses rondan
  el mínimo de 60 casos del INE, a tres meses tienen 582 casos y un margen de 5,43 pp.
- Aparecen transiciones **dentro de 2020**. El par anual 2019-2020 es irrecuperable —2 enlaces de
  80.201 en el release vigente; el conteo exacto depende del mes central— y sigue declarado
  así; a tres meses, MJJ → ASO 2020 enlaza 39.153 personas. No
  cruza la pandemia: la describe por dentro.
- Dos centinelas nuevos protegen el enlace, que es lo único que podría fallar en silencio:
  cero enlaces fuera de desfase y cero reenlace en desfases no múltiplos de tres. Las cinco
  comprobaciones agregadas se probaron **en negativo**: con un defecto inyectado, cada una
  falla sola.

**Costos / límites asumidos**

- **Dos convenciones de nombres** para lo mismo (`ano_base` / `periodo_base`,
  `por_edad_del_ano_base` / `por_edad_del_periodo_base`). Es el precio de no tocar el
  contrato, y se paga en legibilidad del archivo.
- **El servicio MCP no expone el bloque** hasta que se actualice su proyección, que vive en
  otro repositorio. La evidencia queda publicada y legible desde `raw.githubusercontent`, pero
  la herramienta no la muestra. Lo que sí llega de inmediato es el contrato:
  `indicadores.json` ya declara el indicador y el caveat.
- **El horizonte es de tres meses, no de uno.** No responde la pregunta original; responde la
  pregunta más cercana que la encuesta admite, y eso hay que decirlo cada vez.
- Si algún día conviene reestructurar en horizontes, esta decisión habrá que revertirla con
  los dos consumidores coordinados.

## Alternativas consideradas

- **Reestructurar en `horizontes.{doce_meses, tres_meses}`.** Más limpio y simétrico.
  Rechazada: rompe la proyección del servicio MCP y el recorrido del validador a la vez, y el
  servicio está en otro repositorio, así que el despliegue dejaría de ser atómico. La
  simetría no vale una ventana de inconsistencia en producción.
- **Publicar un flujo mensual aproximado** con los trimestres móviles solapados. Rechazada
  sin dudar: sería una matriz con la forma correcta y sin significado, y la capa existe para
  no hacer eso.
- **Renombrar el bloque anual para que los dos usen `periodo_base`.** Rechazada por lo mismo
  que la primera: es un cambio de contrato, y a cambio de estética.
- **Dejar solo el par anual y contestar la pregunta en prosa cuando aparezca.** Rechazada:
  es exactamente lo que ya pasaba, y lo que convierte un hecho medible en una afirmación que
  cada sesión tiene que volver a derivar — o recordar mal.
- **Agregar también los horizontes de 6 y 9 meses**, que el panel permite. No rechazada,
  postergada: no hay todavía una pregunta que los pida, y cada horizonte agrega un bloque que
  hay que validar y documentar. El de tres meses entra porque responde algo que se pregunta.

## Referencias

- Implementación: commit `542b9a5`.
- Regla operativa en la capa: `conocimiento/metodologia.md` §3-quater-bis y §6.
- Contrato: `conocimiento/indicadores.json` → `flujos_de_personas_tres_meses` (v1.5);
  caveat `horizonte-de-tres-meses-no-de-uno` glosado en `hallazgos.json` v3.9.
- Advertencias heredadas: ADR-0001 y `metodologia.md` §3-quater (los flujos no son una
  estimación poblacional).
- Precedente de «se computa, no se hereda»: ADR-0003.
- Precedente de «la variable se verifica contra la fuente»: ADR-0004 — aquí el equivalente
  es verificar la cadencia del panel contra los microdatos en vez de suponerla.
- Principios de diseño aplicados (KB MindTheContext): contrato vs. juicio (protege el
  contrato, expón el juicio); la granularidad sigue al consumo, no a la UI; evidencia ≠
  hallazgo (ante lo no derivable, decirlo en vez de fabricar); decisiones validadas por
  evidencia.
