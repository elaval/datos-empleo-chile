# Metodología y advertencias — capa de conocimiento

Este documento es la **capa de rigor**. Todo agente que use la evidencia o los
hallazgos debe conocer estas reglas antes de afirmar nada. Es la contraparte de
`conocimiento/indicadores.json` (el contrato de *qué* mide cada cosa); aquí está el
*cómo* y el *cuánto confiar*.

Referencia canónica de las fuentes crudas: `../DATOS.md` (o, en el proyecto de
análisis, `DATOS.md`).

---

## 1. Unidad de observación: el trimestre móvil

La ENE publica **trimestres móviles** (medias móviles de 3 meses), identificados por
su **mes central**. Ejemplo: mes central 5 = trimestre **abril-mayo-junio (AMJ)**.

- Una cifra es una media de tres meses, no un dato puntual del mes central.
- **Comparar siempre contra el mismo mes central de años anteriores** (variación
  interanual). El empleo tiene estacionalidad fuerte; la comparación entre trimestres
  consecutivos la confunde. Toda la evidencia de cortes usa esta lógica año-contra-año.

## 1-bis. ⚠️ Doce series anuales, no una: los extremos no se heredan

Hay **una serie anual comparable por mes central**, doce en total, y cada una tiene sus
propios máximos y mínimos. El mismo indicador, en el mismo año, da cifras distintas según
el trimestre móvil desde el que se mire: el mínimo de la desocupación juvenil es 15,00 % en
la serie de trimestres JJA y 14,43 % en la de JAS, ambos en 2013.

A veces cambia la conclusión, no solo el decimal. En 2026 la brecha de desocupación del
tramo 25-34 contra la tasa nacional vale 2,54 pp en la serie JJA —bajo el récord no
pandémico de 2017— y 2,67 pp en la serie JAS, donde **es** el máximo de toda la serie.

Reglas que se siguen de esto:

- Una afirmación de extremo («el máximo», «el más alto desde») o de universalidad («nunca»,
  «en todo el período», «por primera vez») **se computa sobre la serie completa** antes de
  escribirse. No se hereda del release anterior ni se deduce de otra ficha.
- Toda afirmación de extremo **declara sobre qué serie** se midió: la serie anual del mes
  central del release (diecisiete puntos, uno por año) o los 199 trimestres móviles.
- Al cambiar el mes central del release, los extremos **se recalculan**, no se arrastran.

Esto no es una precaución teórica: dos afirmaciones falsas sobrevivieron un release por no
hacerlo. Ver [`ADR-0003`](../docs/decisions/0003-extremos-de-serie.md).

## 2. Ponderación: `fact_cal`

Los agregados de microdatos se calculan **siempre** ponderando por `fact_cal` (factor
de expansión calibrado), nunca contando filas. La población en edad de trabajar (PET)
son las personas de **15 años o más** (`edad >= 15`).

## 3. ⚠️ Recalibración: las cifras NO coinciden con los boletines originales del INE

**El hallazgo metodológico más importante de esta base.** El INE re-expandió los
microdatos históricos con **proyecciones de población actualizadas** (posteriores al
Censo 2017). Los microdatos antiguos traían dos factores:

| Factor | Qué es | Ejemplo FMA 2010 |
|---|---|---|
| `fact` | Original de la época — reproduce el boletín publicado entonces | TD 8,63 %, FT 7.625.805 (= boletín ENE Nº 139: 8,6 %) |
| `fact_cal` | Recalibrado — **es el que usa toda esta base** | TD 8,84 %, FT 7.896.518 |

- Efecto: ~**+0,2 a +0,3 pp** en la TD histórica y ~**+2 pp** en participación, parejo
  entre años. La **forma y el ranking de la serie se conservan**; cambia el nivel absoluto.
- Los microdatos **desde 2022** ya solo traen `fact_cal`.
- **Implicancia para un agente:** las comparaciones *internas* a esta base son
  homogéneas (todos los años en base `fact_cal`) y válidas. Pero **al citar una cifra
  histórica no la contrastes con un boletín antiguo sin advertir la recalibración**.
  Cuando publiques niveles históricos, agrega la nota de método.

## 3-bis. ⚠️ Quiebres de clasificación: no todas las series son continuas

Además de la recalibración, hay **cambios de clasificación** que parten series en dos. No son
errores: son cambios de estándar internacional que el INE adopta.

| Clasificación | Qué clasifica | Corte |
|---|---|---|
| **CIUO-88 → CIUO-08** | La *ocupación* (qué tarea hace la persona) | CIUO-88 hasta 2018, CIUO-08 desde 2017. En microdatos, `b1_ciuo88` viene **vacío desde 2019**. |
| **CISE-93 → CISO-18** | La *situación en la ocupación* (relación laboral) | El INE adopta CISO-18 en AMJ 2026. `categoria_ocupacion` (CISE-93) se mantiene intacta. Ver ADR-0002. |
| **CIIU rev. 3 → CAENES rev. 4** | La *rama de actividad* (a qué se dedica el establecimiento) | CAENES rev. 4 desde **JAS 2017**. Antes, CIIU rev. 3 en `b13_ciiu_rev3`/`b14_ciiu_rev3`, no empalmable a nivel de sección. |

**Reglas prácticas:**

- El bloque `ocupacion_ciuo08` de la evidencia **solo se emite desde 2019**, para que nadie
  construya sin querer una serie que cruce el corte. No mezclar CIUO-88 con CIUO-08.
- El agregado `grupo_ciuo_alta` (G1–G3), que usa la tasa de desajuste educativo, **sí** tiene
  serie larga en la maestra; pero su composición interna cambia de clasificación en el corte:
  la tendencia larga es utilizable, el desglose por grupo hacia atrás no.
- Un salto brusco en una categoría residual (`G10 No identificado`, `NS-NR`) suele indicar
  cambio de codificación, no un fenómeno real. Verificar antes de interpretarlo.
- El bloque `rama_actividad` **solo se emite desde JAS 2017**, por la misma razón.
- **Un renombre puede romper un indicador sin que se note.** Con CISO-18 el INE renombró
  `id` (iniciadores disponibles) a `idisp`; el pipeline rellenaba con NA en vez de fallar, y
  las tasas de subutilización (SU1–SU4) y de presión laboral de AMJ 2026 salieron
  **plausibles pero fabricadas**. Ya está corregido (ADR-0002), y por eso el validador
  recomputa esas tasas desde sus componentes en vez de confiar en la columna publicada.
- **Dos variables con nombre parecido no son la misma variable.** La rama de actividad se
  computa desde `b14_rev4cl_caenes`. El pipeline usaba `r_p_rev4cl_caenes`, que coincide con
  ella en el **90,4 %** de las filas y suma casi el mismo total: las 21 secciones cuadraban,
  los órdenes de magnitud eran creíbles y nada en la coherencia interna fallaba. Lo que no
  cuadraba era el boletín — enseñanza daba +8,5 % donde el INE publica +2,4 %. Se detectó
  **solo** al contrastar contra la fuente externa, y por eso el validador recomputa la rama
  desde `b14` y verifica seis variaciones del boletín n°336 una por una. Ver ADR-0004.

### ⚠️ Quiebre de la formalidad: SON 2026 (CIET 21)

En el boletín 338 (30-12-2026) el INE actualizó la medición de la informalidad laboral según
las directrices de la OIT de la CIET 21 (2023). En los microdatos retiró `ocup_form` y `sector`
y publica cuatro variantes de la primera (`ocup_form_cise`, `ocup_form_cise_jub`,
`ocup_form_ciso`, `ocup_form_ciso_sinjub`) y dos de la segunda (`sector_cise`, `sector_ciso`).
Las oficiales son **`ocup_form_ciso`** y **`sector_ciso`**: reproducen al individuo el
2.130.332 y el 16,3 % del boletín.

- El pipeline conserva los nombres `ocup_form` y `sector`, los llena desde la variante oficial
  **solo cuando el crudo no trae la variable antigua**, y marca la definición fila a fila en
  `ocup_form_def` (`previa` | `ciet21`). Las otras variantes se conservan como columnas.
- **Los dos tramos no son comparables**: con la definición previa SON 2025 marcaba 26,57 %;
  con la nueva, SON 2026 marca 22,58 %. Esa diferencia es de definición.
- Por eso la capa **no publica ninguna cifra que cruce el quiebre**: la variación interanual de
  `snapshot.json → formalidad`, las transiciones formal↔informal de `flujos.json` y la
  `retencion_de_formalidad` de las trayectorias salen como `no_derivable` con la razón. Cada
  período de `series-nacional.json` declara su `informalidad.definicion`.
- El INE **republicó todas las bases desde JAS 2017** con las variables nuevas. Mientras los
  crudos locales anteriores a SON 2026 sean la descarga antigua, la serie tiene el quiebre;
  al volver a descargarlos y reconstruir los microdatos, toda la serie queda en `ciet21` y
  las comparaciones vuelven a existir **sin tocar código**. Antes de reemplazarlos conviene
  archivar los crudos actuales: son la única copia de la definición previa.

## 3-ter. ⚠️ El vínculo contractual tiene universo propio y dos denominadores

El bloque `vinculo_contractual` no describe a los ocupados: describe a los **dependientes**
(asalariados privados y públicos más servicio doméstico, `categoria_ocupacion` 3-6), que son
quienes la ENE pregunta. Empleadores, cuenta propia y familiares no remunerados quedan **fuera
del universo, no en cero**: una proporción de contrato nunca se calcula sobre el total de
ocupados.

Y dentro de ese universo hay una trampa de denominador que se ve venir solo si se lee la
pregunta:

- **`b8`** es «¿tiene contrato escrito?». Su proporción va sobre los dependientes.
- **`b9`** es «la duración de ese **contrato o acuerdo de trabajo**». Se le pregunta a *todos*
  los dependientes, también a quien trabaja con acuerdo de palabra. Su proporción va sobre los
  dependientes **igual que b8** — no sobre los que tienen contrato escrito. Con el denominador
  equivocado, el «% con contrato indefinido» de JAS 2026 sube de 76,22 % a 86,22 %: diez puntos,
  sin que ninguna suma deje de cuadrar.
- **`b10`** (qué tipo de plazo definido) se pregunta solo a quien declaró plazo definido, y trae
  sus propios códigos de no sabe / no responde: los cinco tipos **no** suman el total, y el
  residuo va en `_cobertura`.

La identificación de estas variables se verificó contra una cifra publicada por el INE —98,1 %
de los asalariados públicos con contrato escrito en EFM 2018, documento de trabajo n°1 de mayo
de 2018— y el validador la comprueba en cada corrida. Ver ADR-0004.

## 3-quater. ⚠️ Los flujos no son una estimación poblacional

`flujos.json` sigue a la **misma persona** doce meses, enlazada por `idrph` en el panel
rotativo de la ENE. Es la única pieza de esta capa que mide movimiento de personas en vez de
diferencias entre dos fotos agregadas, y también la única que **no** se puede citar como un
nivel de población. Tres razones, en orden de importancia:

1. **`fact_cal` es transversal.** Representa a la población en un trimestre, no a la
   submuestra que permanece un año. Por eso cada matriz se publica dos veces —sin ponderar y
   ponderada por el factor del año base— y la distancia entre ambas, que llega a dos puntos,
   es parte del resultado. Nunca se dice «X personas pasaron de ocupadas a desocupadas».
2. **La permanencia no es aleatoria.** Ronda el 26 %, y en los dieciséis pares disponibles la
   submuestra enlazada **subestima** la tasa de desocupación del año base. El signo es
   constante, así que no es ruido: es dirección. Cada par declara su magnitud en
   `sesgo_de_permanencia`, que es un dato para tener en mente, no una corrección que se pueda
   restar de las transiciones.
3. **El panel se cortó en 2020.** El par 2019-2020 no es enlazable: un puñado de personas
   sobre una muestra de más de 80 mil (el conteo exacto depende del mes central del release y
   lo declara `flujos.json` → `no_derivable`; en el vigente, 2 de 80.201). No hay
   transición que cruce la pandemia, y un salto 2019-2021 no la reemplaza: son veinticuatro
   meses, no doce.

Lo que sí se puede afirmar: la **forma** de la matriz y cómo cambia entre años, porque el
sesgo opera en la misma dirección en todos los pares. Lo que no: el nivel.

**El corte por edad (`por_edad_del_ano_base`) hereda las tres advertencias y agrega una.** El
tramo es el del **año base**, no el del año de llegada: se sigue a la misma persona, así que
quien tenía 24 al salir sigue contando en 15-24 aunque cumpla 25 por el camino. Sin eso, el
flujo y su denominador describirían poblaciones distintas.

Lo que agrega es un problema de escala: el corte parte las mismas ~21 mil personas enlazadas en
dieciocho filas, y la fila de los desocupados de un tramo ronda las **decenas**. Por eso cada
fila trae su `n`, el campo `alcanza_el_minimo_de_casos_del_ine` —falso bajo 60 casos, el umbral
del propio instituto— y, cuando el año base es 2020 o posterior, el error bajo el diseño en
`precision`. Una fila bajo el mínimo se publica con el aviso puesto en vez de esconderse, porque
el `n` a la vista es más informativo que una ausencia sin explicar. **Antes de comparar dos
tramos hay que mirar el intervalo de la DIFERENCIA**, igual que en §3-quinquies.

Ese intervalo cubre el muestreo dentro de la submuestra enlazada. **No** cubre el sesgo de
permanencia, que tiene signo y se mide aparte: un intervalo angosto no lo compensa.

El caso que motivó el bloque: de los desocupados de 55 a 64 años en JAS 2025, el 34,4 % había
salido de la fuerza de trabajo doce meses después, contra el 19,2 % de los de 25 a 34. La
diferencia es de 15,2 pp contra un error de 6,5 pp, así que se lee. Calculada antes con la
fórmula de muestreo aleatorio simple inflada a ojo, la misma diferencia quedaba por debajo del
umbral y se habría descartado un hallazgo real: el atajo no solo exagera el error, lo exagera lo
suficiente para borrar cosas que están ahí.

## 3-quater-bis. El panel son seis entrevistas cada tres meses — y por eso no hay flujo mensual

El panel rotativo de la ENE vuelve a entrevistar a la misma persona **cada tres meses, seis
veces, cubriendo quince meses**. Está medido sobre las entrevistas de 2022 a 2026, reenlazando
la misma `idrph` de 15 años o más:

| desfase | 1 mes | 2 meses | 3 meses | 6 meses | 9 meses | 12 meses | 15 meses | 18 meses |
|---|---|---|---|---|---|---|---|---|
| reenlace | **0,0 %** | **0,0 %** | 67,6 % | 50,7 % | 36,6 % | 23,9 % | 11,8 % | **0,0 %** |

El espaciamiento es exacto, no aproximado: en las 342.570 parejas consecutivas de personas con
seis entrevistas, la separación es de tres meses en el **100 %** de los casos.

La tabla de arriba se midió una vez, sobre 2022-2026, y cubre desfases largos que un par de
trimestres no alcanza. Lo que **se recomputa en cada release** es el tramo corto, en
`flujos.json` → `tres_meses.reenlace_por_desfase`: sobre los seis meses de entrevista contiguos
que cubren el par, los desfases de 1, 2, 4 y 5 meses dan **cero** —sobre 2,3 millones de
entrevistas base en el de un mes— y el de 3 meses da 74,5 %. Solo reenlaza en múltiplos de tres,
y el validador lo exige: si un desfase que no es múltiplo de tres deja de ser cero, cambió el
operativo del INE o el enlace está cruzando personas distintas.

**Los dos ceros del principio son la respuesta a una pregunta que va a volver.** Cuando se
pregunte cómo se reparte el alza de ocupados del último mes —qué categoría, qué nivel educativo,
qué tipo de contrato traen «los empleos nuevos»—, la respuesta es que **no se puede abrir en
entradas y salidas, y no por una carencia de esta capa**: la encuesta no vuelve a entrevistar a
nadie al mes siguiente, así que no existe la observación que haría falta. La variación entre dos
trimestres móviles vecinos es un saldo neto entre dos fotos que además comparten dos de sus tres
meses. Lo que sí se puede desglosar es el **nivel** de cada categoría en cada trimestre y su
diferencia; eso es otra cosa, y conviene decir cuál es.

Hay además una trampa previa que hay que esquivar antes de contar nada: **aparecer en varios
trimestres móviles no es ser entrevistado varias veces**. Una entrevista de septiembre entra en
jul-sep, ago-oct y sep-nov. Medido entre 2023 y 2026: de 1.500.198 entrevistas distintas,
1.436.530 aparecen en exactamente tres trimestres móviles. Por eso el enlace se hace sobre
(`idrph`, mes de entrevista) y nunca sobre el trimestre: confundirlos convierte una observación
en tres.

El enlace por `idrph` se verificó por coherencia: entre quienes tienen más de una entrevista, el
sexo coincide en 99,75 %, la región en 99,997 %, y el avance de edad entre entrevistas
consecutivas es plausible en 99,40 %. Queda del orden de medio punto de enlaces falsos, que es
poco pero no cero.

### Qué agrega el horizonte de tres meses (`flujos.json` → `tres_meses`)

La capa publicaba solo el par a doce meses. El desfase de tres meses se agregó porque da tres
cosas que el anual no puede dar:

1. **Casi el triple de muestra enlazada** — 57.872 personas contra 20.624 en el release vigente,
   con una permanencia de 70,0 % contra 25,8 %. El corte por edad deja de tener celdas de
   decenas de casos: la de los desocupados de 15 a 24, que a doce meses ronda el mínimo del INE,
   a tres meses tiene 582 casos y un margen de 5,43 pp.
2. **Transiciones dentro de 2020.** El par anual 2019-2020 es irrecuperable —2 enlaces de
   80.201— y así seguirá declarado. A tres meses, MJJ → ASO 2020 enlaza 39.153 personas
   (67,2 %). No «cruza» la pandemia, pero la describe por dentro, que es más de lo que había.
3. **El perfil de quienes ENTRAN al empleo** (`quienes_entran_al_empleo`), que es la pregunta
   que el saldo agregado no responde. Se publica siempre contra el perfil de quienes ya estaban
   ocupados, porque una composición de entrantes sola no significa nada.

El sesgo de permanencia es **menor** a tres meses que a doce, porque cae menos gente, pero no
desaparece ni cambia de signo: se mide en cada par, igual que en el bloque anual. Y el horizonte
es de tres meses, no de uno: no responde qué pasó en el último mes publicado.

**Las tres advertencias de §3-quater valen enteras aquí.** `fact_cal` sigue siendo transversal,
la permanencia sigue sin ser aleatoria, y nada de este bloque es un nivel poblacional: ni el
perfil de los entrantes ni, sobre todo, el saldo entre entradas y salidas de la submuestra. Ese
saldo sirve para poner a escala el neto —a tres meses los flujos brutos rondan el 11 % del stock
ocupado en cada dirección, contra un neto de décimas— y para nada más. No reemplaza a la
variación agregada ni la contradice.

Cinco comprobaciones del validador cuidan el bloque. La que importa es el centinela del enlace:
**`enlaces_descartados_por_desfase` tiene que ser cero**, porque el panel revisita cada tres
meses y nada más; un solo enlace a otro desfase significa que el cruce está tomando trimestres
que no se corresponden, y la matriz saldría igual de plausible estando mal. Las otras cuatro
comprueban que cada fila sume 100 %, que los enlaces no superen la muestra, que el último par
llegue al release y que la permanencia a tres meses supere la del par anual.

## 3-quater-ter. Trayectorias: la secuencia dice cosas que el par esconde

Los dos bloques anteriores miden **pares**: un origen y un destino. Un par no distingue a quien
estuvo ocupado todo el año de quien entró, salió y volvió: los dos aparecen como «ocupado →
ocupado». `flujos.json` → `trayectorias` usa cinco puntos seguidos del panel —cada tres meses,
cubriendo doce— como una **secuencia**, con una ventana por año.

Cada punto se busca por desfase exacto sobre la clave (`idrph`, mes de entrevista menos el
desfase), así que el intervalo entre puntos es de tres meses por construcción. Las secuencias se
publican como texto con un carácter por punto —`O` ocupado, `D` desocupado, `F` fuera de la
fuerza de trabajo— **del punto más antiguo al trimestre del release**: `OFFFF` es quien estaba
ocupado hace un año y lleva nueve meses fuera de la fuerza de trabajo.

### Las tres cosas que agrega

1. **Estabilidad.** En las dieciséis ventanas, entre **66,6 % y 69,5 %** de las personas con
   trayectoria completa están en el mismo estado en los cinco puntos, y dos secuencias
   —ocupado siempre y fuera de la fuerza de trabajo siempre— concentran cerca del 70 %. Un par
   origen-destino no puede mostrarlo.
2. **Exposición contra foto.** La tasa de desocupación mide un instante; la trayectoria mide a
   cuánta gente le pasó en doce meses. La razón entre ambas va de **2,8 a 3,7** según la
   ventana: pasa por la desocupación cerca del triple de gente de la que aparece desocupada en
   la foto, y casi nadie lo está en los cinco puntos. **La razón es lo citable; los dos niveles,
   no**, porque vienen de una submuestra sesgada.
3. **Retención asimétrica de la formalidad.** El par da el flujo neto entre formal e informal;
   la secuencia da la probabilidad de salir de cada uno, y no se parecen: quien empieza formal
   termina formal en más del 90 % de los casos, mientras que **cerca de tres cuartos de los
   informales siguen informales** doce meses después (`retencion_de_formalidad.segun_el_primer_punto`).
   Disponible desde las ventanas que terminan en 2018: `ocup_form` no existe antes de 2017, y
   las ventanas anteriores lo declaran en vez de dejar un `null`.

### Lo que NO agrega

**No son horizontes pareados nuevos.** Los desfases de 6 y 9 meses aparecen como puntos
*intermedios* de una ventana de doce, no como matrices origen-destino propias: esas siguen
postergadas (ADR-0005). Quien necesite la matriz a seis meses no la encontrará en este bloque.

### ⚠️ Las ventanas no son comparables en su TAMAÑO

La permanencia del panel a doce meses **cayó**: alrededor del 35 % entre 2010 y 2017, alrededor
del 25 % desde 2021, con el corte en 2018-2019. Por eso el porcentaje de trayectorias completas
baja de ~34 % en las ventanas viejas a ~19 % en las nuevas. **Eso es atrición del panel, no un
cambio del mercado laboral**, y confundirlo sería fácil. La tabla va recomputada en cada release
en `comparabilidad_entre_ventanas.reenlace_por_desfase_y_ano_pct`, por la misma razón del
ADR-0005: el panel es un hecho del operativo del INE, no una constante. Lo comparable entre
ventanas es la **estructura** —estabilidad, razón de exposición, retención—, no el tamaño.

La ventana que cruza 2019-2020 no existe: cero trayectorias completas, declarada en
`no_derivable`. Las de 2018-2019 y 2020-2021 sí, con muestra reducida.

### ⚠️ `fact_cal` NO corrige el sesgo de esta submuestra, y está medido

Sobrevivir cinco entrevistas selecciona hogares que no se mudan: la submuestra es **más vieja y
menos activa** que la muestra del trimestre. `sesgo_de_la_submuestra` publica los indicadores de
la muestra completa y de las trayectorias, **con y sin ponderar**, justamente para que se vea
que ponderar no cierra la brecha: `fact_cal` está calibrado a la muestra completa del trimestre,
no a quien permanece doce meses, y aplicarlo la abre un poco más. Todo lo del bloque se lee como
**estructura de transiciones**; para niveles está la evidencia transversal de la capa.

Dos límites más del cálculo, los dos declarados en el propio bloque:

- **`retencion_de_formalidad` y `persistencia_de_categoria` se calculan SOLO entre quienes están
  ocupados en los cinco puntos.** No describen a quien entra o sale del empleo, que es
  precisamente el grupo con más informalidad. En el release vigente, los que entran en el último
  tramo son 64,7 % informales contra 20,6 % de los que llevan la ventana completa ocupados.
- **Una persona puede haber sido entrevistada en los cinco puntos y no tener trayectoria
  completa.** El módulo de actividad de la ENE empieza a los 15 años, así que quien cumplió 15
  durante la ventana queda sin estado en los puntos previos: fue entrevistado, pero estaba fuera
  del universo. No es pérdida de enlace, y por eso va dicho en `enlace.nota_de_cobertura` en vez
  de quedar como una diferencia inexplicada entre dos conteos.

Siete comprobaciones del validador cuidan el bloque, y las dos que importan son centinelas del
**enlace**, que es lo único que podría fallar en silencio —un cruce de personas distintas daría
secuencias igual de plausibles y describiría a nadie—: la permanencia tiene que **decaer** al
exigir más puntos del panel, y el reenlace tiene que **decaer con el desfase** dentro de cada
año. Las otras cinco comprueban que cada secuencia tenga un estado por punto y del glosario, que
el `n` de cada secuencia cuadre con su porcentaje, que las distribuciones sumen 100 %, que la
exposición no sea menor que la foto, que el perfil de los entrantes nunca vaya sin su contraste
y que la última ventana llegue al release. Las nueve se probaron en negativo: con un defecto
inyectado, cada una falla sola.

## 3-quinquies. ⚠️ Una diferencia pequeña entre grupos puede ser solo muestreo

La ENE es una muestra **estratificada por conglomerados**, no aleatoria simple. Tratarla como
simple subestima el error: en la TD nacional de JAS 2026 el efecto de diseño es **2,29**, así que
el error verdadero es 1,5 veces el que daría la fórmula ingenua.

`precision.json` publica, para las tasas nacionales y para cada grupo de cada corte, **las tres
tasas** —desocupación (`td`), participación (`tp`) y ocupación (`to`)— con su error estándar, su
intervalo al 95 %, su coeficiente de variación, su efecto de diseño y la variación interanual con
intervalo propio. Tres reglas de lectura, y la segunda es la que más se incumple:

1. **El intervalo cubre el error de muestreo y nada más.** No dice nada sobre respuestas mal
   declaradas, no respuesta ni errores de clasificación.
2. **Para comparar dos grupos, el intervalo que corresponde es el de su DIFERENCIA**, no el de
   cada uno. Dos intervalos que se solapan no prueban que las cifras sean iguales.
3. **No hay intervalos antes de NDE 2019**: los microdatos públicos no traen el conglomerado
   antes de esa fecha, y rellenar con una fórmula de muestreo aleatorio simple sería peor que no
   tener la cifra.

**Cada tasa de un grupo va sobre su propio denominador.** La TD de un grupo se calcula sobre su
**fuerza de trabajo**; la TP y la TO, sobre su **población en edad de trabajar**. Por eso el
`n_muestral` de la TP y la TO es mayor que el de la TD en el mismo grupo, y los errores de las dos
no son comparables entre sí. Es el error fácil de cometer al abrir estas tasas por corte: con el
denominador de la TD las cifras siguen pareciendo plausibles y los errores salen más chicos.

**Un grupo casi siempre tiene el intervalo más ancho que el nacional, pero no siempre.** Un grupo
es una submuestra, así que su error suele ser mayor. La excepción aparece cuando el grupo cubre
casi toda la muestra y lo que queda fuera es muy distinto: los chilenos son el 95 % de la muestra
y su TP (60,5 % en ASO 2026) está 20 pp por debajo de la de los extranjeros (80,6 %), que además
están concentrados en pocos conglomerados. La varianza de **composición** que ese 5 % le mete a la
cifra nacional pesa más que lo que los chilenos pierden al quedarse sin él, así que el intervalo
de la variación de su TP sale más angosto que el nacional (±0,70 contra ±0,75 pp). Se verificó en
cada año con diseño, de 2022 a 2026: no es un desvío del release. En la TD, donde la brecha entre
los dos grupos es chica, el efecto no aparece y el intervalo del grupo sí es más ancho.

El caso que motivó este bloque: el ranking regional de alzas de la desocupación en JAS 2026 era
Los Lagos +2,20 pp, Maule +2,14 y O'Higgins +2,07. La diferencia entre la primera y la segunda es
de **0,05 pp contra un intervalo de ±2,47 pp** para esa diferencia. El orden del podio es ruido, y
sin el intervalo no había forma de saberlo: las tres cifras parecen igual de sólidas.

**Donde no hay intervalo, hay un n.** Las secciones de rama (CAENES) no tienen intervalo
publicado: `precision.json` cubre tasas, no niveles por rama. Lo que sí viaja con cada sección,
desde esta versión, son sus **casos muestrales** —el año del release, el previo y la tabla
`casos_muestrales_por_ano` desde JAS 2017—, junto con el indicador
`alcanza_el_minimo_de_casos_del_ine`. El criterio es el del propio INE: **bajo 60 casos una celda
no se lee**. No es un sustituto del intervalo y no debe tratarse como uno — un n holgado no vuelve
precisa una diferencia chica, y dos secciones con n cómodo pueden diferir dentro del ruido—, pero
separa lo que se puede mirar de lo que no.

El caso concreto: «Organizaciones y órganos extraterritoriales» pasó de 1.107 a 2.891 ocupados
entre JAS 2019 y JAS 2026, **+161 %**, el alza más grande de las 21 secciones. Descansa sobre
**seis casos muestrales en 2019 y siete en 2026**. Ordenada junto a las demás encabezaba el
ranking y aplastaba la escala de cualquier gráfico que la incluyera; con su n a la vista, se
excluye del gráfico y se publica marcada. Sin el n, esa cifra se ve exactamente igual de sólida
que el +31,4 % de salud, que descansa sobre 3.158 casos.

## 4. ⚠️ Escala de las tasas: depende de la tabla de origen

- Tabla **maestra** (`ene_trimestre_totales.parquet`) y **esta capa de conocimiento**:
  tasas en **0–100** (ej. `td = 9.44` = 9,44 %).
- Tabla de **deltas** (`totales_con_deltas.parquet`): tasas en **0–1**.

Toda la evidencia de `conocimiento/` está en **0–100**. No vuelvas a multiplicar por 100.

## 5. Cómo se computa cada cosa (provenance)

| Bloque de evidencia | Fuente | Método |
|---|---|---|
| Nacional (serie completa, todos los meses) | tabla maestra | Lectura directa de columnas (autoritativo, calza con INE). |
| Composición por categoría / sector | tabla maestra | Columnas `categoria_*`, serie nacional completa. |
| Cortes por sexo / edad / región | microdatos del mes central del release | `fact_cal` ponderado, `edad>=15`; un archivo apila todos los años de ese trimestre → serie anual comparable. |

Consistencia verificada: el nacional computado de microdatos calza **exactamente** con
la tabla maestra (misma ponderación `fact_cal`).

## 6. Límites de interpretación (qué NO permite esta base)

- **No permite atribuir causalidad.** La evidencia describe *qué* pasó y su tendencia,
  no *por qué*. Un shock (ej. de precios) puede tener efectos rezagados que un trimestre
  no aísla.
- **La identidad `ft = o + do` es aritmética, no causal.** Explica cómo se reparte una
  variación, no por qué la economía generó (o no) los empleos.
- **Muestral:** cortes muy finos (ej. una región × un grupo etario × un año) pueden tener
  alto error muestral. Los cortes de esta capa son de una sola dimensión por eso.
- **Formalidad e informalidad** tienen serie consistente **desde 2017** (definición OIT). **Desde SON 2026 la definición cambió** (CIET 21): ver §3-bis, «Quiebre de la formalidad».
- **No permite abrir en entradas y salidas la variación de un mes.** El panel revisita a la
  misma persona cada tres meses, nunca al mes siguiente: el reenlace a uno y a dos meses es
  CERO. «Quiénes son los empleos nuevos del último mes» no tiene respuesta con esta encuesta;
  a tres meses sí (sección 3-quater-bis).
- **Las trayectorias del panel no dan niveles, y su tamaño no se compara entre ventanas.**
  Describen la estructura de las transiciones de una submuestra más vieja y menos activa que la
  muestra del trimestre, y `fact_cal` no lo corrige. La caída del porcentaje de trayectorias
  completas entre las ventanas viejas y las nuevas es atrición del panel, no un cambio del
  mercado laboral (sección 3-quater-ter).

## 7. Escala de escalas rápida (cheat-sheet para el agente)

- Tasas de esta capa: **0–100**.
- Conteos: personas (no miles).
- `delta_<x>`: variación interanual absoluta. `delta_rel_<x>`: en %. `delta_pp_<x>`: en
  puntos porcentuales (solo tasas).
- Comparación válida = mismo mes central, año contra año.
- Un extremo («máximo», «mínimo», «nunca») se computa sobre la serie completa y se dice
  sobre qué serie: hay doce, una por mes central (sección 1-bis).
