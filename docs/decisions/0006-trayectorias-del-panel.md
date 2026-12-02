# ADR-0006 — La secuencia es un objeto propio: las trayectorias entran como tercera clave hermana, y la atrición del panel se publica

- **Estado:** Aceptada
- **Fecha:** 2026-12-02
- **Ámbito:** `conocimiento/evidencia/flujos.json` + `conocimiento/indicadores.json` +
  `conocimiento/hallazgos/hallazgos.json` + `conocimiento/metodologia.md` +
  `scripts/generar_conocimiento.py` + `scripts/validar_conocimiento.py`
- **Decide sobre:** si la capa publica secuencias además de pares, dónde van, y qué hace con un
  cambio del operativo del INE que vuelve incomparables los tamaños de la serie.

---

## Contexto

La capa publicaba dos horizontes de flujo, los dos **pares**: origen y destino a doce meses
(ADR-0001) y a tres (ADR-0005). Un par no distingue a quien estuvo ocupado todo el año de quien
entró, salió y volvió: los dos aparecen como «ocupado → ocupado». La distinción no es un matiz,
es la diferencia entre un mercado estable y uno que rota.

La pregunta llegó por el camino habitual —un ejercicio sobre los encuestados del release
vigente, hecho primero en un scratchpad— y produjo tres cifras que ningún par de la capa podía
dar:

| | medido sobre la ventana ASO 2025 → ASO 2026 |
|---|---|
| mismo estado en los cinco puntos | **69,2 %** |
| pasó por la desocupación alguna vez / desocupado en la foto | **14,0 % / 5,0 %** |
| sigue informal viniendo de informal / sigue formal viniendo de formal | **73,1 % / 94,1 %** |

La segunda fila es la que más cambia una lectura pública: la tasa de desocupación mide un
instante y a casi el triple de gente le pasó el episodio en doce meses. La tercera convierte «la
informalidad bajó dos puntos» en una pregunta distinta —*quién* sale de la informalidad—, y la
respuesta es que casi nadie.

### Lo que apareció al generar la serie completa, y no estaba en el ejercicio

Al computar las dieciséis ventanas (no solo la del release) salió un hecho que el ejercicio
puntual no podía ver: **la permanencia del panel a doce meses cayó**, de ~35 % entre 2010 y 2017
a ~25 % desde 2021, con el corte en 2018-2019. El porcentaje de trayectorias completas baja en
consecuencia de ~34 % a ~19 %.

Esa caída tiene forma de hallazgo —«el empleo se volvió menos estable»— y no lo es: es atrición
del operativo del INE. Publicar la serie sin decirlo habría sembrado exactamente esa lectura.

## Decisión

### 1. La secuencia es un objeto propio, y entra como tercera clave hermana

`flujos.json` → `trayectorias`, junto a `pares` y `tres_meses`, que quedan **byte-idénticos**
(comprobado clave por clave contra `HEAD` antes de comitear: solo cambió la fecha de generación
en `_meta.json` y `snapshot.json`).

Se consideró archivo aparte —`evidencia/trayectorias.json`— y perdió por dos razones. El
servicio MCP lee la evidencia en vivo y ya trae este archivo: una clave nueva viaja con él,
mientras que un archivo nuevo necesita registrarse en el servicio, que vive en otro
repositorio. Y la evidencia derivada del panel queda en un solo lugar, con sus advertencias
compartidas, en vez de partirse en dos sin ganancia. El costo es tamaño: `flujos.json` pasa de
736 a 883 KB.

Es el mismo principio de **contrato vs. juicio** del ADR-0005, aplicado por tercera vez: el
esquema que otros leen es contrato y se protege; lo que se agrega encima puede crecer.

### 2. Esto NO levanta la postergación de los horizontes de 6 y 9 meses

El ADR-0005 postergó los pares de 6 y 9 meses «hasta que haya una pregunta que los pida». Este
bloque **no** es esa pregunta: los desfases de 6 y 9 meses aparecen como puntos *intermedios* de
una ventana de doce, no como matrices origen-destino propias. La distinción va declarada en el
propio bloque (`que_no_agrega`), en el contrato (`no_es_un_horizonte_pareado`) y en la
metodología, porque un lector que ve «5 puntos, desfases 12-9-6-3-0» puede concluir
razonablemente que la matriz a seis meses está ahí. No está.

### 3. La atrición del panel se publica junto a la serie que vuelve incomparable

`comparabilidad_entre_ventanas` lleva el reenlace por desfase **y por año**, recomputado en cada
release, con la nota de que lo comparable entre ventanas es la estructura y nunca el tamaño.

El orden importa: la advertencia no está en un documento aparte que haya que ir a buscar, está
en el mismo objeto que contiene las dieciséis ventanas. Es la regla de **el rigor viaja con el
dato**: quien lee los tamaños tiene la razón de su caída en la misma estructura.

Y se recomputa, no se transcribe, por el precedente del ADR-0003 y el ADR-0005: el panel es un
hecho del operativo del INE, no una constante. Si la atrición sigue cambiando, la tabla lo
muestra; transcrita, seguiría ahí plausible y falsa.

### 4. Un `null` de la fuente se declara, no se deja en blanco

`ocup_form` no existe en los microdatos antes de 2017, así que `retencion_de_formalidad` no es
computable en las ventanas que terminan antes de 2018. En vez de un `null` —que se lee como un
hueco de esta capa— el campo devuelve `{"no_derivable": "…la variable aparece desde 2017…"}`, y
el generador distingue si la causa es la ausencia de la variable o la falta de casos.

Es **evidencia ≠ hallazgo** en su parte incómoda otra vez: decir qué falta y por qué, en vez de
dejar que el consumidor adivine.

### 5. Se publica que `fact_cal` NO corrige el sesgo, medido en las dos versiones

En los bloques de pares, `fact_cal` se publicaba junto a la versión sin ponderar con la
advertencia de que es transversal. Aquí se da un paso más, porque está medido: aplicarlo a la
submuestra **abre** la brecha en vez de cerrarla (−2,12 pp en la tasa de ocupación contra −1,64
sin ponderar, en el release vigente). `sesgo_de_la_submuestra` publica las dos comparaciones
completas para que el lector vea la no-corrección en lugar de leerla como afirmación.

Una reponderación del panel —calibrar un factor propio para la submuestra— se consideró y se
descartó para este bloque: sería un estimador nuevo, no una lectura de los microdatos, y la capa
no publica estimadores propios sin un lab que los valide.

### 6. Las secuencias se publican como texto, y solo las frecuentes

Un carácter por punto (`O`/`D`/`F`), del punto más antiguo al release, con su glosario en el
bloque. Se publican las doce más frecuentes de cada ventana, no las 243 posibles: en el release
vigente se observan 239 secuencias distintas, dos concentran el 69 % y de la octava en
adelante todas están bajo el 1 %. El conteo
de distintas y el de posibles van igual, para que se vea que la cola es larga y no se publica.

El orden del texto es parte del contrato y el validador lo defiende indirectamente: la
exposición acumulada a la desocupación no puede ser menor que la foto del último punto, lo que
solo se cumple si la secuencia se lee en el orden declarado.

## Consecuencias

**Positivas**

- Tres lecturas que la capa no podía dar: estabilidad, exposición acumulada contra foto, y
  retención asimétrica de la formalidad. Las dos primeras son estables en las dieciséis ventanas
  (66,6–69,5 % y razón 2,8–3,7), así que son estructura y no ruido de un trimestre.
- La caída de la permanencia del panel queda documentada **como artefacto**, con su tabla al
  lado. Antes no estaba en ninguna parte de la capa.
- Dos centinelas nuevos del enlace, que es lo único que puede fallar en silencio: la permanencia
  tiene que decaer al exigir más puntos, y el reenlace tiene que decaer con el desfase dentro de
  cada año. Un cruce de personas distintas rompe las dos. Las siete comprobaciones agregadas se
  probaron **en negativo** con nueve defectos inyectados: cada una falla sola.
- El costo de generación es despreciable: 6 s sobre cuatro parquets, contra los ~40 minutos que
  ya toma `build_precision`.

**Costos / límites asumidos**

- **`flujos.json` crece a 883 KB** y se lee en vivo. Si sigue creciendo habrá que partirlo, y
  entonces la decisión 1 se revierte con el servicio MCP coordinado.
- **El servicio MCP no expone el bloque** hasta que se actualice su proyección, que vive en otro
  repositorio — igual que pasó con `tres_meses`. Lo que llega de inmediato es el contrato.
- **La submuestra es más vieja y menos activa**, y no hay corrección disponible. Todo el bloque
  se lee como estructura; para niveles sigue estando la evidencia transversal.
- **Dos convenciones de nombres más**: `ventanas` donde los otros bloques usan `pares`, y
  `sesgo_de_la_submuestra` donde usan `sesgo_de_permanencia`. Son objetos distintos —una
  secuencia no es un par— así que aquí la asimetría es informativa, no deuda.
- La retención de formalidad y la persistencia de categoría **solo describen a quien no sale del
  empleo**, que es el grupo con menos informalidad. Va dicho en cada bloque, pero es el límite
  más fácil de olvidar al citar.

## Alternativas consideradas

- **Archivo propio `evidencia/trayectorias.json`.** Más limpio: una secuencia no es un par.
  Rechazada por el despliegue —el servicio MCP tendría que registrar el archivo nuevo desde otro
  repositorio— y porque partiría las advertencias compartidas del panel en dos.
- **Reponderar la submuestra** con un factor propio para corregir la composición. Rechazada
  para este bloque: es un estimador nuevo, no una lectura de los microdatos, y necesitaría un
  lab controlado que lo valide antes de publicarse. Lo que sí entra es la MEDICIÓN del sesgo,
  con y sin `fact_cal`.
- **Publicar solo la ventana del release.** Rechazada: es justamente lo que hace imposible
  distinguir estructura de artefacto. Sin las dieciséis ventanas no se habría visto que la
  estabilidad es estable y que el tamaño no lo es, que es la decisión 3 entera.
- **Publicar las 243 secuencias posibles de cada ventana.** Rechazada por tamaño y por ruido: la
  cola son celdas de un puñado de casos que nadie puede leer. Se publican las doce más
  frecuentes y el conteo de distintas.
- **Guardar la ventana de seis puntos** (quince meses, el largo completo del panel). No
  rechazada, postergada: el sexto punto reduce la submuestra a la mitad otra vez y la pregunta
  que llegó es de doce meses. Si aparece una que pida quince, el bloque admite el punto extra
  sin cambiar de forma.
- **Dejar el ejercicio en el scratchpad y contarlo en prosa.** Rechazada por lo mismo que en el
  ADR-0005: es lo que convierte un hecho medible en algo que cada sesión tiene que volver a
  derivar, o recordar mal.

## Referencias

- Regla operativa en la capa: `conocimiento/metodologia.md` §3-quater-ter y §6.
- Contrato: `conocimiento/indicadores.json` → `trayectorias_del_panel` (v1.6); caveats
  `trayectorias-del-panel-no-dan-niveles` y `atricion-del-panel-no-es-mercado-laboral`
  glosados en `hallazgos.json` v3.10.
- Precedente directo: ADR-0005 (clave hermana; la cadencia se recomputa; el perfil de los
  entrantes nunca va solo — esta última regla se hereda entera en
  `historia_de_los_ocupados_del_ultimo_punto`).
- Precedente de «se computa, no se hereda»: ADR-0003.
- Advertencias heredadas: ADR-0001 y `metodologia.md` §3-quater.
- Principios de diseño aplicados (KB MindTheContext): contrato vs. juicio; evidencia ≠ hallazgo
  (el rigor viaja con el dato; ante lo no derivable, decirlo en vez de fabricar); la
  granularidad sigue al consumo, no a la UI; decisiones validadas por evidencia.
