"""Genera la CAPA DE CONOCIMIENTO (`conocimiento/`) desde los datos procesados.

Esta capa se ubica entre los datos crudos y los reportes/respuestas. Produce
artefactos que un agente (Claude u otro) puede consumir para construir
conocimiento de orden superior sin re-procesar los datos crudos.

Tres estratos:
  1. Contexto/contrato (estable, AUTORADO a mano): ontologia.md, indicadores.json,
     metodologia.md, README.md.  -> NO los toca este script.
  2. Evidencia (REGENERABLE, este script): hechos computados y verificables.
  3. Hallazgos (curados, AUTORADOS): insights sobre la evidencia.  -> NO los toca.

Este script solo (re)genera el estrato 2 (evidencia/). Re-ejecutar tras cada
publicación del INE:  python -m scripts.generar_conocimiento

Fuentes:
  - Nacional + composición (categoría/sector) : tabla maestra agregada
    (autoritativa, calza con INE, serie completa 2010->hoy, todos los meses).
  - Cortes por sexo / edad / región          : microdatos ponderados por fact_cal,
    usando el archivo del mes central del último release (apila todos los años de
    ese trimestre -> serie anual comparable que controla estacionalidad).
"""
from __future__ import annotations

import datetime
import json
import math
import pathlib
import statistics

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

ROOT = pathlib.Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "processed"
MAESTRA = DATA / "agregados" / "integrado" / "ene_trimestre_totales.parquet"
MICRO_DIR = DATA / "microdatos"
OUT = ROOT / "conocimiento" / "evidencia"

# --- Diccionarios de dominio (contrato de codificación de los microdatos) ---
MESES_CENTRALES = {
    1: ("DEF", "diciembre-enero-febrero", "ene-01-def"),
    2: ("EFM", "enero-febrero-marzo", "ene-02-efm"),
    3: ("FMA", "febrero-marzo-abril", "ene-03-fma"),
    4: ("MAM", "marzo-abril-mayo", "ene-04-mam"),
    5: ("AMJ", "abril-mayo-junio", "ene-05-amj"),
    6: ("MJJ", "mayo-junio-julio", "ene-06-mjj"),
    7: ("JJA", "junio-julio-agosto", "ene-07-jja"),
    8: ("JAS", "julio-agosto-septiembre", "ene-08-jas"),
    9: ("ASO", "agosto-septiembre-octubre", "ene-09-aso"),
    10: ("SON", "septiembre-octubre-noviembre", "ene-10-son"),
    11: ("OND", "octubre-noviembre-diciembre", "ene-11-ond"),
    12: ("NDE", "noviembre-diciembre-enero", "ene-12-nde"),
}

SEXO = {1: "Hombre", 2: "Mujer"}

REGION = {
    1: "Tarapacá", 2: "Antofagasta", 3: "Atacama", 4: "Coquimbo",
    5: "Valparaíso", 6: "O'Higgins", 7: "Maule", 8: "Biobío",
    9: "La Araucanía", 10: "Los Lagos", 11: "Aysén", 12: "Magallanes",
    13: "Metropolitana", 14: "Los Ríos", 15: "Arica y Parinacota", 16: "Ñuble",
}

# Grupos etarios construidos desde la variable continua `edad` (población 15+).
def _bin_edad(d):
    """Tramo etario de cada fila, o NA fuera de los tramos definidos."""
    out = pd.Series(pd.NA, index=d.index, dtype=object)
    for lo, hi, lab in GRUPOS_EDAD:
        out[(d["edad"] >= lo) & (d["edad"] <= hi)] = lab
    return out


GRUPOS_EDAD = [
    (15, 24, "15-24"),
    (25, 34, "25-34"),
    (35, 44, "35-44"),
    (45, 54, "45-54"),
    (55, 64, "55-64"),
    (65, 200, "65 y más"),
]

# Composición de ocupados por categoría ocupacional (columnas de la maestra).
CATEGORIA_COLS = {
    "empleador": "categoria_empleador",
    "cuenta_propia": "categoria_cuenta_propia",
    "asalariado_sector_privado": "categoria_asalariado_sector_privado",
    "asalariado_sector_publico": "categoria_asalariado_sector_publico",
    "servicio_domestico": "categoria_servicio_domestico",
    "familiar_no_remunerado": "categoria_familiar_personal_no_remunerado",
}

# CISO-18 (segundo nivel). El INE publica ciso1/ciso2 en las bases trimestrales
# solo desde AMJ 2026: antes de esa fecha las columnas vienen NA (no hay serie
# retropolable desde microdatos públicos; ver ADR-0002). NO comparable con
# CATEGORIA_COLS (CISE-93): fusiona servicio doméstico, mueve familiares no
# remunerados a dependientes y separa contratistas dependientes.
CISO18_COLS = {
    "empleador": "ciso_empleador",
    "cuenta_propia": "ciso_cuenta_propia",
    "contratista_dependiente": "ciso_contratistas_dependientes",
    "asalariado_sector_privado": "ciso_asalariado_sector_privado",
    "asalariado_sector_publico": "ciso_asalariado_sector_publico",
    "servicio_domestico": "ciso_servicio_domestico",
    "familiar_no_remunerado": "ciso_familiar_no_remunerado",
}

# Nivel educacional alcanzado por los ocupados (columnas de la maestra).
# OJO: no suman exactamente el total de ocupados — hay casos sin dato de nivel.
EDUCACION_COLS = {
    "sin_basica_completa": "o_sin_basica_completa",
    "basica_completa": "o_ed_basica_completa",
    "media_completa": "o_ed_media_completa",
    "superior_completa": "o_ed_sup_completa",
}
EDUCACION_SUPERIOR_COLS = {
    "cft": "o_ed_sup_cft",
    "instituto_profesional": "o_ed_sup_ip",
    "universitaria": "o_ed_sup_univ",
}
# Desajuste educativo: ocupados CON educación superior según la calificación del puesto
# que ocupan (CIUO). `no_alta` = trabaja en un puesto que no requiere alta calificación.
DESAJUSTE_COLS = {
    "sup_en_puesto_alta_calificacion": "o_ed_sup_ciuo_alta",
    "sup_en_puesto_no_alta_calificacion": "o_ed_sup_ciuo_no_alta",
    "puestos_alta_calificacion_total": "grupo_ciuo_alta",
}

# Jornada: tramos de horas HABITUALES declaradas por los ocupados.
# Suman `o_declaran_horas` (no el total de ocupados: hay quienes no declaran horas).
# Contexto legal: la Ley 21.561 reduce la jornada máxima de 45 h a 40 h por fases —
# 44 h desde el 26-abr-2024, 42 h desde el 26-abr-2026 y 40 h desde el 26-abr-2028.
JORNADA_COLS = {
    "h_1_30": "horas_1_30",
    "h_31_39": "horas_31_39",
    "h_40": "horas_40",
    "h_41_44": "horas_41_44",
    "h_45": "horas_45",
    "h_46_mas": "horas_46_mas",
}
JORNADA_ETIQUETA = {
    "h_1_30": "1 a 30 h",
    "h_31_39": "31 a 39 h",
    "h_40": "40 h exactas",
    "h_41_44": "41 a 44 h",
    "h_45": "45 h exactas",
    "h_46_mas": "46 h o más",
}

# Fases de la Ley 21.561, por fecha de entrada en vigencia.
LEY_JORNADA_FASES = (
    (datetime.date(2024, 4, 26), 44),
    (datetime.date(2026, 4, 26), 42),
    (datetime.date(2028, 4, 26), 40),
)
LEY_JORNADA_PREVIA = 45  # jornada máxima antes de la primera fase
MES_NOMBRE = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
              "agosto", "septiembre", "octubre", "noviembre", "diciembre")


def _meses_del_trimestre(ano: int, mes_central: int) -> list[tuple[int, int]]:
    """Los tres meses (año, mes) que componen el trimestre móvil de ese mes central."""
    idx = ano * 12 + (mes_central - 1)
    return [((k // 12), (k % 12) + 1) for k in (idx - 1, idx, idx + 1)]


def _fase_jornada(ano: int, mes: int):
    """La fase de la Ley 21.561 vigente al EMPEZAR ese mes, o None si es anterior a todas.

    Un mes cuenta dentro de una fase solo si empieza en o después de su fecha de
    vigencia. Como cada fase entra a regir un 26 de abril, el abril correspondiente
    queda siempre del lado anterior: lo capta a medias y no se le atribuye.
    """
    inicio = datetime.date(ano, mes, 1)
    vigente = None
    for fecha, horas in LEY_JORNADA_FASES:
        if inicio >= fecha:
            vigente = (fecha, horas)
    return vigente


def _nota_jornada_legal(ano: int, mes_central: int) -> str:
    """Describe cómo se sitúa el trimestre móvil frente a las fases de la Ley 21.561.

    Se CALCULA, no se escribe a mano: un texto fijo queda falso en cuanto avanza el
    release. La versión anterior afirmaba «el trimestre AMJ 2026 capta solo
    parcialmente la fase de 42 h» y siguió diciéndolo en JJA y JAS 2026, cuando ya
    era falso.
    """
    etiqueta = f"{MESES_CENTRALES[mes_central][0]} {ano}"
    meses = _meses_del_trimestre(ano, mes_central)
    fases = [_fase_jornada(a, m) for a, m in meses]

    def legible(fase):
        fecha, _ = fase
        return f"{fecha.day} de {MES_NOMBRE[fecha.month - 1]} de {fecha.year}"

    if len(set(fases)) == 1:
        fase = fases[0]
        if fase is None:
            primera_fecha, primera_horas = LEY_JORNADA_FASES[0]
            return (f"El trimestre {etiqueta} es anterior a la primera fase de la Ley "
                    f"21.561 ({primera_horas} h desde el "
                    f"{primera_fecha.day} de {MES_NOMBRE[primera_fecha.month - 1]} de "
                    f"{primera_fecha.year}): la jornada máxima legal de sus tres meses "
                    f"es {LEY_JORNADA_PREVIA} h.")
        return (f"El trimestre {etiqueta} está enteramente dentro de la fase de "
                f"{fase[1]} h, vigente desde el {legible(fase)}.")

    ultima = fases[-1]
    posteriores = sum(1 for f in fases if f == ultima)
    cuenta = {1: "uno de sus tres meses es posterior",
              2: "dos de sus tres meses son posteriores"}[posteriores]
    return (f"El trimestre {etiqueta} cae en la transición a la fase de {ultima[1]} h, "
            f"vigente desde el {legible(ultima)}: {cuenta}.")

# Grupos ocupacionales CIUO-08 (clasificación vigente).
# ⚠ QUIEBRE DE SERIE: la ENE usó CIUO-88 hasta 2018 y CIUO-08 desde 2017 (2017-2018 traen
# ambas). Las series por grupo ocupacional NO son continuas antes de 2019: por eso este
# bloque solo se emite desde CIUO08_DESDE.
CIUO08_DESDE = 2019
CIUO08_COLS = {
    "g1_directivos_gerentes": "grupo_ciuo08_1",
    "g2_profesionales_cientificos": "grupo_ciuo08_2",
    "g3_tecnicos_nivel_medio": "grupo_ciuo08_3",
    "g4_apoyo_administrativo": "grupo_ciuo08_4",
    "g5_servicios_y_comercio": "grupo_ciuo08_5",
    "g6_agropecuarios_pesqueros": "grupo_ciuo08_6",
    "g7_artesanos_operarios": "grupo_ciuo08_7",
    "g8_operadores_maquinas": "grupo_ciuo08_8",
    "g9_ocupaciones_elementales": "grupo_ciuo08_9",
    "g10_no_identificado": "grupo_ciuo08_10",
    "sin_clasificacion": "grupo_ciuo08_nsnr",
}
CIUO08_ETIQUETA = {
    "g1_directivos_gerentes": "G1 Directivos y gerentes",
    "g2_profesionales_cientificos": "G2 Profesionales y científicos",
    "g3_tecnicos_nivel_medio": "G3 Técnicos de nivel medio",
    "g4_apoyo_administrativo": "G4 Apoyo administrativo",
    "g5_servicios_y_comercio": "G5 Servicios y comercio",
    "g6_agropecuarios_pesqueros": "G6 Agropecuarios y pesqueros",
    "g7_artesanos_operarios": "G7 Artesanos y operarios",
    "g8_operadores_maquinas": "G8 Operadores de máquinas",
    "g9_ocupaciones_elementales": "G9 Ocupaciones elementales",
    "g10_no_identificado": "G10 No identificado",
    "sin_clasificacion": "Sin clasificación / NS-NR",
}
# Los grupos 1-3 componen la "alta calificación" que usa el desajuste educativo.
CIUO08_ALTA = ["g1_directivos_gerentes", "g2_profesionales_cientificos", "g3_tecnicos_nivel_medio"]

# Composición de la desocupación. Partición EXACTA de `do`: quien perdió un empleo
# (cesante) y quien busca por primera vez. Serie completa desde 2010-02.
DESOCUPADOS_COLS = {
    "cesantes": "cesantes",
    "busca_trabajo_primera_vez": "busca_trabajo_por_primera_vez",
}
DESOCUPADOS_ETIQUETA = {
    "cesantes": "Cesantes (tuvieron empleo antes)",
    "busca_trabajo_primera_vez": "Buscan trabajo por primera vez",
}

# Rama de actividad económica del empleo principal: CAENES rev. 4, 21 secciones.
# Se construye desde `b14_rev4cl_caenes` (ver el comentario de las reglas en
# generar_totales_trimestrales.py: `r_p_rev4cl_caenes` es otra variable y no
# reproduce el boletín del INE).
# ⚠ El INE publica esta clasificación desde JAS 2017. Antes la vigente
# era CIIU rev. 3, que NO es empalmable con esta a nivel de sección: los trimestres
# anteriores salen en NA y el bloque del snapshot no se emite.
# ⚠ Las 21 secciones NO suman el total de ocupados: hay casos sin rama declarada.
# El residuo se expone en `_cobertura` (igual que en educación y jornada).
RAMA_COLS = {f"r{i:02d}": f"rama_{i}" for i in range(1, 22)}
RAMA_ETIQUETA = {
    "r01": "Agricultura, ganadería, silvicultura y pesca",
    "r02": "Explotación de minas y canteras",
    "r03": "Industrias manufactureras",
    "r04": "Suministro de electricidad, gas, vapor y aire acondicionado",
    "r05": "Suministro de agua, alcantarillado y gestión de residuos",
    "r06": "Construcción",
    "r07": "Comercio al por mayor y al por menor",
    "r08": "Transporte y almacenamiento",
    "r09": "Alojamiento y servicio de comidas",
    "r10": "Información y comunicaciones",
    "r11": "Actividades financieras y de seguros",
    "r12": "Actividades inmobiliarias",
    "r13": "Actividades profesionales, científicas y técnicas",
    "r14": "Servicios administrativos y de apoyo",
    "r15": "Administración pública y defensa",
    "r16": "Enseñanza",
    "r17": "Salud humana y asistencia social",
    "r18": "Actividades artísticas, de entretenimiento y recreativas",
    "r19": "Otras actividades de servicios",
    "r20": "Hogares como empleadores",
    "r21": "Organizaciones y órganos extraterritoriales",
}


def _casos_por_rama(micro: pd.DataFrame) -> dict[int, dict[str, int]]:
    """Casos muestrales por sección CAENES y año, en el mes central de los cortes.

    El nivel ponderado dice cuánta gente hay; este número dice sobre cuántas observaciones
    descansa esa cifra, que es lo que decide si se puede leer (ver MIN_CASOS_INE). Sin él,
    una sección de dos mil personas estimadas desde seis casos se parece en el JSON a otra
    de dos mil estimada desde seiscientos, y solo una de las dos se sostiene.

    Se cuenta sobre `b14_rev4cl_caenes` y `activ == 1`, el mismo universo con el que el
    validador recomputa los niveles: contarlo de otra forma daría un n que no corresponde
    a la cifra que acompaña. El código 999 es «sin sección declarada», no una sección.
    """
    oc = micro[micro["activ"] == 1]
    cuenta = oc.groupby(["ano_trimestre", "b14_rev4cl_caenes"], dropna=True).size()
    out: dict[int, dict[str, int]] = {}
    for (ano, cod), n in cuenta.items():
        cod = int(cod)
        clave = f"r{cod:02d}" if cod <= 21 else "sin_seccion_declarada"
        out.setdefault(int(ano), {})[clave] = int(n)
    return out


# Tipo de vínculo contractual de los dependientes (asalariados privados y públicos +
# servicio doméstico): categoria_ocupacion 3-6, que es exactamente el universo que
# responde b8/b9 en la ENE. Serie completa desde 2010-02.
#
# ⚠ DOS DENOMINADORES DISTINTOS, y confundirlos infla la cifra:
#   · «% con contrato escrito» se calcula sobre los dependientes (b8);
#   · «% indefinido» TAMBIÉN se calcula sobre los dependientes, no sobre los que tienen
#     contrato escrito, porque b9 pregunta por la duración del «contrato O ACUERDO de
#     trabajo» y se le hace a todos los dependientes, con contrato escrito o sin él.
#
# Identificación de las variables verificada contra una cifra publicada por el INE
# (ver ADR-0004 y el comentario de las reglas en generar_totales_trimestrales.py).
CONTRATO_COLS = {
    "con_contrato_escrito": "dep_contrato_escrito",
    "sin_contrato_escrito": "dep_sin_contrato_escrito",
    "plazo_indefinido": "dep_plazo_indefinido",
    "plazo_definido": "dep_plazo_definido",
}
CONTRATO_DEFINIDO_COLS = {
    "temporada": "dep_definido_temporada",
    "obra_o_proyecto": "dep_definido_obra",
    "menos_de_3_meses": "dep_definido_menos_3_meses",
    "renovable_anual": "dep_definido_renovable_anual",
    "reemplazo": "dep_definido_reemplazo",
}
CONTRATO_VIA_COLS = {
    "directo_con_la_empresa": "dep_contratado_directamente",
    "contratista_o_subcontratista": "dep_subcontratado",
    "empresa_de_servicios_temporales": "dep_servicios_temporales",
    "enganchador_agricola": "dep_enganchador",
}
CONTRATO_ETIQUETA = {
    "con_contrato_escrito": "Con contrato escrito",
    "sin_contrato_escrito": "Sin contrato escrito (acuerdo de palabra)",
    "plazo_indefinido": "Contrato o acuerdo indefinido",
    "plazo_definido": "Contrato o acuerdo de plazo definido",
    "temporada": "Limitado a la temporada",
    "obra_o_proyecto": "Por obra, proyecto o faena",
    "menos_de_3_meses": "Menos de tres meses (prueba o práctica)",
    "renovable_anual": "Renovable una vez al año",
    "reemplazo": "Por reemplazo",
    "directo_con_la_empresa": "Directamente con la empresa donde trabaja",
    "contratista_o_subcontratista": "Con un contratista o subcontratista",
    "empresa_de_servicios_temporales": "Con una empresa de servicios temporales",
    "enganchador_agricola": "Con un enganchador (contratista agrícola)",
}

CATEGORIA_ETIQUETA = {
    "empleador": "Empleador",
    "cuenta_propia": "Cuenta propia",
    "asalariado_sector_privado": "Asalariado sector privado",
    "asalariado_sector_publico": "Asalariado sector público",
    "servicio_domestico": "Personal de servicio doméstico",
    "familiar_no_remunerado": "Familiar o personal no remunerado",
}


def _round(x, nd=0):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return None
    return round(float(x), nd)


def core_indicadores(sub: pd.DataFrame) -> dict:
    """Indicadores núcleo (ponderados por fact_cal) para un subconjunto 15+ de microdatos.

    Incluye `n` = tamaño muestral SIN ponderar (nº de personas encuestadas en el grupo).
    Sirve como señal de fragilidad: n bajo ⇒ mayor error muestral (ej. regiones chicas).
    """
    w = sub["fact_cal"]
    pet = w.sum()
    o = w[sub["activ"] == 1].sum()
    do = w[sub["activ"] == 2].sum()
    ft = o + do
    return {
        "n": int(len(sub)),
        "pet": _round(pet),
        "ft": _round(ft),
        "o": _round(o),
        "do": _round(do),
        "td": _round(100 * do / ft, 2) if ft else None,
        "tp": _round(100 * ft / pet, 2) if pet else None,
        "to": _round(100 * o / pet, 2) if pet else None,
    }


def yoy(actual: dict, previo: dict | None) -> dict:
    """Variación interanual (nivel absoluto y % para stocks; puntos porcentuales para tasas)."""
    if previo is None:
        return {}
    d = {}
    for k in ("pet", "ft", "o", "do"):
        if actual.get(k) is not None and previo.get(k) is not None:
            base = previo[k]
            d[f"delta_{k}"] = _round(actual[k] - base)
            d[f"delta_rel_{k}"] = _round(100 * (actual[k] / base - 1), 2) if base else None
    for k in ("td", "tp", "to"):
        if actual.get(k) is not None and previo.get(k) is not None:
            d[f"delta_pp_{k}"] = _round(actual[k] - previo[k], 2)
    return d


# --------------------------------------------------------------------------
# 1. NACIONAL — desde la tabla maestra (serie completa, autoritativa)
# --------------------------------------------------------------------------
# --- Quiebre de la medición de formalidad (SON 2026, CIET 21) -----------------------------
# Desde SON 2026 el INE mide la informalidad con las directrices de la CIET 21 y retiró la
# variable anterior. `construir_panel_microdatos.py` conserva el nombre `ocup_form` y marca
# en `ocup_form_def` con qué definición viene cada fila (previa | ciet21). Las dos NO son
# comparables: toda cifra que compare dos períodos exige que la definición coincida, y si no
# coincide se publica `no_derivable` con la razón, nunca una variación fabricada.
DEF_PREVIA, DEF_CIET21 = "previa", "ciet21"
NO_DERIVABLE_QUIEBRE_FORMALIDAD = (
    "Los dos períodos miden la formalidad con definiciones distintas: el INE adoptó en SON "
    "2026 las directrices de la CIET 21 (variable ocup_form_ciso) y retiró la variable "
    "anterior. La diferencia entre ambos mezcla cambio de definición con cambio real y no es "
    "derivable de los microdatos que usa esta capa. El INE republicó las bases desde JAS 2017 "
    "con la definición nueva: al incorporarlas, esta comparación vuelve a existir.")


def _leer_micro(path, columns):
    """Lee un Parquet de microdatos tolerando los construidos antes del quiebre.

    Un Parquet anterior al cambio no trae `ocup_form_def`: por construcción todo lo que
    mide formalidad en él usa la definición previa.
    """
    disponibles = set(pq.read_schema(path).names)
    df = pd.read_parquet(path, columns=[c for c in columns if c in disponibles])
    if "ocup_form_def" in columns and "ocup_form_def" not in df.columns:
        df["ocup_form_def"] = pd.Series(pd.NA, index=df.index, dtype="string")
        df.loc[df["ocup_form"].isin([1, 2]), "ocup_form_def"] = DEF_PREVIA
    return df


def definiciones_formalidad():
    """{(año, mes_central): definición} leyendo la marca de los doce Parquet de microdatos."""
    out = {}
    for _, (_, _, nombre) in MESES_CENTRALES.items():
        path = MICRO_DIR / f"{nombre}.parquet"
        if not path.exists():
            continue
        d = _leer_micro(path, ["ano_trimestre", "mes_central", "ocup_form", "ocup_form_def"])
        d = d[d["ocup_form_def"].notna()]
        for (ano, mc), g in d.groupby(["ano_trimestre", "mes_central"]):
            defs = sorted(g["ocup_form_def"].unique())
            # Un período con dos definiciones a la vez sería un crudo mal armado.
            assert len(defs) == 1, f"formalidad con dos definiciones en {ano}-{mc}: {defs}"
            out[(int(ano), int(mc))] = defs[0]
    return out


def build_nacional(maestra: pd.DataFrame, defs_formalidad: dict | None = None):
    defs_formalidad = defs_formalidad or {}
    m = maestra.sort_values(["ano_trimestre", "mes_central"]).copy()
    m["ano"] = m["ano_trimestre"].astype(int)
    m["mes_central"] = m["mes_central"].astype(int)

    serie = []
    for _, r in m.iterrows():
        fila = {
            "ano": int(r["ano"]),
            "mes_central": int(r["mes_central"]),
            "trimestre": MESES_CENTRALES[int(r["mes_central"])][0],
            "pet": _round(r["pet"]),
            "ft": _round(r["ft"]),
            "o": _round(r["o"]),
            "do": _round(r["do"]),
            "td": _round(r["td"], 2),
            "tp": _round(r["tp"], 2),
            "to": _round(r["to"], 2),
            "composicion_ocupados": {
                k: _round(r[col]) for k, col in CATEGORIA_COLS.items() if col in m.columns
            },
            # NA antes de AMJ 2026 (inicio de publicación CISO-18; ver ADR-0002)
            "ciso18": {
                k: _round(r[col]) for k, col in CISO18_COLS.items() if col in m.columns
            },
            "informalidad": {
                "o_formal": _round(r["o_formal"]) if "o_formal" in m.columns else None,
                "o_informal": _round(r["o_informal"]) if "o_informal" in m.columns else None,
                "toi": _round(r["toi"], 2) if "toi" in m.columns else None,
                # previa | ciet21 | None (antes de JAS 2017). Dos períodos con definición
                # distinta NO son comparables: ver `quiebre` en snapshot.json → formalidad.
                "definicion": defs_formalidad.get((int(r["ano"]), int(r["mes_central"]))),
            },
            "sexo_ocupados": {
                "hombres": _round(r["o_hombres"]) if "o_hombres" in m.columns else None,
                "mujeres": _round(r["o_mujeres"]) if "o_mujeres" in m.columns else None,
            },
            # Partición exacta de los desocupados; serie completa desde 2010-02.
            "composicion_desocupados": {
                k: _round(r[col]) for k, col in DESOCUPADOS_COLS.items() if col in m.columns
            },
            # NA antes de JAS 2017 (inicio de CAENES rev. 4 en la ENE).
            "rama_actividad": {
                k: _round(r[col]) for k, col in RAMA_COLS.items() if col in m.columns
            },
            # Vínculo contractual de los dependientes; serie completa desde 2010-02.
            "vinculo_contractual": {
                "dependientes": (_round(r["categoria_dependientes"])
                                 if "categoria_dependientes" in m.columns else None),
                **{k: _round(r[col]) for k, col in CONTRATO_COLS.items() if col in m.columns},
                "plazo_definido_por_tipo": {
                    k: _round(r[col]) for k, col in CONTRATO_DEFINIDO_COLS.items()
                    if col in m.columns
                },
                "via_de_contratacion": {
                    k: _round(r[col]) for k, col in CONTRATO_VIA_COLS.items() if col in m.columns
                },
            },
            "educacion": {
                k: _round(r[col]) for k, col in EDUCACION_COLS.items() if col in m.columns
            },
            "educacion_superior": {
                k: _round(r[col]) for k, col in EDUCACION_SUPERIOR_COLS.items() if col in m.columns
            },
            "desajuste_educativo": {
                k: _round(r[col]) for k, col in DESAJUSTE_COLS.items() if col in m.columns
            },
            # Solo desde 2019: antes la clasificación vigente era CIUO-88 (ver CIUO08_DESDE).
            "ocupacion_ciuo08": (
                {k: _round(r[col]) for k, col in CIUO08_COLS.items() if col in m.columns}
                if int(r["ano"]) >= CIUO08_DESDE else None
            ),
            # Subutilización laboral (OIT). Las tasas dependen de `id` (iniciadores
            # disponibles): ver el quiebre CISO-18 en metodologia.md §3-bis.
            "subutilizacion": {
                "tasas": {k: _round(r[k], 2) for k in ("su1", "su2", "su3", "su4", "tpl")
                          if k in m.columns},
                "componentes": {
                    "desocupados": _round(r["do"]),
                    "iniciadores_disponibles": _round(r["id"]) if "id" in m.columns else None,
                    "parcial_involuntario": _round(r["tpi"]) if "tpi" in m.columns else None,
                    "fuerza_trabajo_potencial": _round(r["ftp"]) if "ftp" in m.columns else None,
                    "ocupados_que_buscaron_empleo": _round(r["obe"]) if "obe" in m.columns else None,
                    "fuerza_trabajo": _round(r["ft"]),
                    "fuerza_trabajo_ampliada": _round(r["fta"]) if "fta" in m.columns else None,
                },
            },
            "jornada": {
                "tramos": {
                    k: _round(r[col]) for k, col in JORNADA_COLS.items() if col in m.columns
                },
                "promedio_horas_habituales": (
                    _round(r["promedio_horas_habituales"], 2)
                    if "promedio_horas_habituales" in m.columns else None
                ),
                "parcial_involuntario": _round(r["tpi"]) if "tpi" in m.columns else None,
                "parcial_voluntario": _round(r["tpv"]) if "tpv" in m.columns else None,
                "o_declaran_horas": (
                    _round(r["o_declaran_horas"]) if "o_declaran_horas" in m.columns else None
                ),
            },
        }
        serie.append(fila)
    return serie


# --------------------------------------------------------------------------
# 2. CORTES — desde microdatos del mes central del último release
# --------------------------------------------------------------------------
def build_cortes(micro: pd.DataFrame):
    m = micro[micro["edad"] >= 15].copy()
    anos = sorted(m["ano_trimestre"].dropna().astype(int).unique())

    def serie_por_grupo(asignar_clave):
        """asignar_clave: fn(df)->Series con la clave de grupo. Devuelve {clave:[filas por año]}."""
        tmp = m.copy()
        tmp["_grupo"] = asignar_clave(tmp)
        salida = {}
        for (ano, grupo), sub in tmp.groupby(["ano_trimestre", "_grupo"]):
            if pd.isna(grupo):
                continue
            salida.setdefault(grupo, {})[int(ano)] = core_indicadores(sub)
        # a lista ordenada por año
        return {
            g: [{"ano": a, **vals} for a, vals in sorted(por_ano.items())]
            for g, por_ano in salida.items()
        }

    def edad_bin(df):
        e = df["edad"]
        out = pd.Series(index=df.index, dtype=object)
        for lo, hi, lab in GRUPOS_EDAD:
            out[(e >= lo) & (e <= hi)] = lab
        return out

    def nacionalidad_bin(df):
        # nacionalidad = código de país ISO (152 = Chile); extranjero = cualquier otro válido.
        return df["nacionalidad"].apply(
            lambda x: "Chileno/a" if x == 152 else ("Extranjero/a" if pd.notna(x) else None)
        )

    cortes = {
        "sexo": {
            "etiqueta_dim": "Sexo",
            "grupos": serie_por_grupo(lambda df: df["sexo"].map(SEXO)),
        },
        "edad": {
            "etiqueta_dim": "Grupo de edad",
            "grupos": serie_por_grupo(edad_bin),
        },
        "region": {
            "etiqueta_dim": "Región",
            "grupos": serie_por_grupo(lambda df: df["region"].map(REGION)),
        },
        "nacionalidad": {
            "etiqueta_dim": "Nacionalidad",
            "grupos": serie_por_grupo(nacionalidad_bin),
        },
    }
    return cortes, anos


# --------------------------------------------------------------------------
# 3. SNAPSHOT + TENDENCIAS
# --------------------------------------------------------------------------
def build_snapshot(serie_nac, cortes, release, generado, casos_rama=None):
    ult = serie_nac[-1]
    # previo = mismo mes central, año anterior
    prev = next(
        (f for f in reversed(serie_nac[:-1])
         if f["mes_central"] == ult["mes_central"] and f["ano"] == ult["ano"] - 1),
        None,
    )
    nac = {k: ult[k] for k in ("pet", "ft", "o", "do", "td", "tp", "to")}
    nac["delta_yoy"] = yoy(nac, {k: prev[k] for k in nac} if prev else None)

    cortes_snap = {}
    for dim, obj in cortes.items():
        filas = []
        for clave, serie in obj["grupos"].items():
            if not serie:
                continue
            actual = serie[-1]
            previo = next((s for s in reversed(serie[:-1]) if s["ano"] == actual["ano"] - 1), None)
            fila = {"clave": clave, "n": actual.get("n"),
                    **{k: actual.get(k) for k in ("pet", "ft", "o", "do", "td", "tp", "to")}}
            fila["delta_yoy"] = yoy(fila, previo)
            filas.append(fila)
        cortes_snap[dim] = {"etiqueta_dim": obj["etiqueta_dim"], "grupos": filas}

    # S1: composición de ocupados CON variación interanual (mismo mes central, año previo).
    comp_ult = ult["composicion_ocupados"]
    comp_prev = prev["composicion_ocupados"] if prev else None

    def _comp_entry(valor, base):
        e = {"o": valor}
        if base is not None and valor is not None:
            e["delta_o"] = _round(valor - base)
            e["delta_rel_o"] = _round(100 * (valor / base - 1), 2) if base else None
        return e

    composicion = {
        cat: _comp_entry(comp_ult.get(cat), comp_prev.get(cat) if comp_prev else None)
        for cat in comp_ult
    }
    # Agregados de lectura frecuente: asalariados (dependientes) vs. independientes.
    def _suma(cats, d):
        return sum(d[c] for c in cats if d.get(c) is not None) if d else None

    AGG = {
        "asalariados": ["asalariado_sector_privado", "asalariado_sector_publico"],
        "independientes": ["empleador", "cuenta_propia"],
    }
    composicion["_agregados"] = {
        nombre: _comp_entry(_suma(cats, comp_ult), _suma(cats, comp_prev))
        for nombre, cats in AGG.items()
    }

    # CISO-18: solo si el release tiene datos (desde AMJ 2026). Sin serie previa
    # en microdatos públicos, el delta interanual existirá recién cuando el año
    # anterior también traiga la clasificación (AMJ 2027 en adelante).
    ciso_ult = ult.get("ciso18") or {}
    ciso_prev = (prev.get("ciso18") or {}) if prev else {}
    total_o = nac.get("o")
    ciso18 = None
    if any(v is not None for v in ciso_ult.values()):
        ciso18 = {
            "nota": (
                "Clasificación CISO-18 (segundo nivel). Publicada por el INE en las bases "
                "trimestrales desde AMJ 2026: no hay serie previa reproducible desde microdatos "
                "públicos, y NO es comparable con composicion_ocupados (CISE-93). Ver ADR-0002."
            ),
            "categorias": {
                cat: {
                    "o": v,
                    "pct_ocupados": _round(100 * v / total_o, 2) if total_o else None,
                    **(
                        {
                            "delta_o": _round(v - ciso_prev[cat]),
                            "delta_rel_o": _round(100 * (v / ciso_prev[cat] - 1), 2),
                        }
                        if ciso_prev.get(cat) is not None else {}
                    ),
                }
                for cat, v in ciso_ult.items() if v is not None
            },
        }

    # Formalidad del empleo (partición de ocupados; serie robusta desde 2017).
    inf_ult = ult["informalidad"]
    inf_prev = prev["informalidad"] if prev else None
    # La variación interanual solo existe si los dos períodos usan la misma definición.
    comparable = bool(inf_prev) and inf_prev.get("definicion") == inf_ult.get("definicion")
    base_inf = inf_prev if comparable else None
    formalidad = {
        "definicion": inf_ult.get("definicion"),
        "o_formal": _comp_entry(inf_ult.get("o_formal"), base_inf.get("o_formal") if base_inf else None),
        "o_informal": _comp_entry(inf_ult.get("o_informal"), base_inf.get("o_informal") if base_inf else None),
        "tasa_ocupacion_informal": {"toi": inf_ult.get("toi")},
    }
    if base_inf and base_inf.get("toi") is not None and inf_ult.get("toi") is not None:
        formalidad["tasa_ocupacion_informal"]["delta_pp"] = _round(inf_ult["toi"] - base_inf["toi"], 2)
    if inf_prev and not comparable:
        formalidad["quiebre"] = {
            "definicion_actual": inf_ult.get("definicion"),
            "definicion_hace_un_ano": inf_prev.get("definicion"),
            "variacion_interanual": {"no_derivable": NO_DERIVABLE_QUIEBRE_FORMALIDAD},
        }

    # Composición de la desocupación: cesantía vs. primera búsqueda. Partición exacta
    # de `do`, así que el residuo de `_cobertura` debe ser 0.
    des_ult = ult["composicion_desocupados"]
    des_prev = prev["composicion_desocupados"] if prev else None
    total_do = nac.get("do")
    desocupados = {
        "nota": "Partición exacta de los desocupados: cesantes son quienes tuvieron un "
                "empleo antes y lo perdieron; el resto busca trabajo por primera vez. "
                "La distinción separa destrucción de empleo de dificultad de entrada.",
        "grupos": {
            k: {
                "etiqueta": DESOCUPADOS_ETIQUETA[k],
                "pct_desocupados": _round(100 * v / total_do, 2) if (v and total_do) else None,
                **_comp_entry(v, (des_prev or {}).get(k)),
            }
            for k, v in des_ult.items()
        },
    }
    suma_des = sum(v for v in des_ult.values() if v is not None)
    desocupados["_cobertura"] = {
        "suma_grupos": _round(suma_des),
        "desocupados": _round(total_do),
        "residuo": _round(total_do - suma_des) if total_do is not None else None,
    }

    # Vínculo contractual de los dependientes. Las dos proporciones que importan van con
    # su denominador escrito al lado, porque son distintas de lo que el lector supone:
    # el «% indefinido» se calcula sobre todos los dependientes, no sobre los que tienen
    # contrato escrito (b9 pregunta por «contrato o acuerdo», ver CONTRATO_COLS).
    vc_ult = ult.get("vinculo_contractual") or {}
    vc_prev = (prev.get("vinculo_contractual") or {}) if prev else {}
    contrato = None
    if vc_ult.get("dependientes"):
        dep, dep_prev = vc_ult["dependientes"], vc_prev.get("dependientes")

        def _prop(clave):
            v, vp = vc_ult.get(clave), vc_prev.get(clave)
            e = {"etiqueta": CONTRATO_ETIQUETA[clave], "personas": v,
                 "pct_dependientes": _round(100 * v / dep, 2) if (v and dep) else None}
            if v is not None and vp is not None:
                e["delta_personas"] = _round(v - vp)
                if dep_prev:
                    e["delta_pp"] = _round(100 * v / dep - 100 * vp / dep_prev, 2)
            return e

        contrato = {
            "nota": ("Vínculo contractual de los dependientes (asalariados privados y "
                     "públicos más servicio doméstico), que son quienes la ENE pregunta. "
                     "Empleadores, cuenta propia y familiares no remunerados quedan fuera "
                     "del universo, no en cero."),
            "denominador": {"dependientes": dep,
                            "delta_dependientes": (_round(dep - dep_prev) if dep_prev else None)},
            "contrato_escrito": {k: _prop(k) for k in
                                 ("con_contrato_escrito", "sin_contrato_escrito")},
            "duracion": {k: _prop(k) for k in ("plazo_indefinido", "plazo_definido")},
            "plazo_definido_por_tipo": {
                k: {"etiqueta": CONTRATO_ETIQUETA[k],
                    **_comp_entry(v, (vc_prev.get("plazo_definido_por_tipo") or {}).get(k))}
                for k, v in (vc_ult.get("plazo_definido_por_tipo") or {}).items()
            },
            "via_de_contratacion": {
                k: {"etiqueta": CONTRATO_ETIQUETA[k],
                    "pct_dependientes": _round(100 * v / dep, 2) if (v and dep) else None,
                    **_comp_entry(v, (vc_prev.get("via_de_contratacion") or {}).get(k))}
                for k, v in (vc_ult.get("via_de_contratacion") or {}).items()
            },
        }
        esc = (vc_ult.get("con_contrato_escrito") or 0) + (vc_ult.get("sin_contrato_escrito") or 0)
        dur = (vc_ult.get("plazo_indefinido") or 0) + (vc_ult.get("plazo_definido") or 0)
        tipos = sum(v for v in (vc_ult.get("plazo_definido_por_tipo") or {}).values() if v)
        definido = vc_ult.get("plazo_definido") or 0
        contrato["_cobertura"] = {
            "nota": "El residuo son dependientes que no saben o no responden la pregunta.",
            "dependientes": dep,
            "responden_contrato_escrito": _round(esc),
            "sin_dato_contrato_escrito": _round(dep - esc),
            "responden_duracion": _round(dur),
            "sin_dato_duracion": _round(dep - dur),
            # b10 se pregunta SOLO a quien declara plazo definido, y tiene sus propios
            # códigos de no sabe / no responde: los tipos no cierran contra el total.
            "suma_tipos_de_plazo": _round(tipos),
            "plazo_definido": _round(definido),
            "sin_dato_tipo_de_plazo": _round(definido - tipos),
        }

    # Rama de actividad económica (CAENES rev. 4). Solo si el release la trae.
    rama = None
    ram_ult = ult.get("rama_actividad") or {}
    if any(v is not None for v in ram_ult.values()):
        ram_prev = (prev.get("rama_actividad") or {}) if prev else {}
        # Casos muestrales: los del año del release y los del previo, para que cada celda
        # viaje con el n que la sostiene. Solo desde el primer año con rama publicada: antes
        # de ese trimestre la variable existe en los microdatos pero no hay nivel que
        # acompañar, y publicar el n invitaría a una comparación que el quiebre no admite.
        casos = casos_rama or {}
        ano_ult, ano_prev = int(ult["ano"]), (int(prev["ano"]) if prev else None)
        desde_rama = min((int(f["ano"]) for f in serie_nac
                          if f["mes_central"] == ult["mes_central"]
                          and any(v is not None for v in (f.get("rama_actividad") or {}).values())),
                         default=ano_ult)
        n_ult, n_prev = casos.get(ano_ult, {}), casos.get(ano_prev, {}) if ano_prev else {}
        rama = {
            "clasificacion": "CAENES rev. 4 (21 secciones)",
            "nota_quiebre": "La ENE clasifica la rama con CAENES rev. 4 desde JAS 2017. Antes "
                            "usaba CIIU rev. 3, que no es empalmable a nivel de sección: no "
                            "existe serie de rama anterior a ese trimestre.",
            "nota_casos": "Cada sección viaja con sus casos muestrales. El INE no lee una "
                          f"celda bajo {MIN_CASOS_INE} casos: cuando "
                          "`alcanza_el_minimo_de_casos_del_ine` es falso, el nivel está "
                          "publicado pero no se sostiene y no debe citarse ni ordenarse "
                          "contra los demás. Los casos NO son un intervalo de confianza: "
                          "un n holgado no vuelve precisa una diferencia chica.",
            "ramas": {
                k: {
                    "etiqueta": RAMA_ETIQUETA[k],
                    "pct_ocupados": _round(100 * v / total_o, 2) if (v and total_o) else None,
                    **_comp_entry(v, ram_prev.get(k)),
                    "casos_muestrales": n_ult.get(k),
                    "casos_muestrales_previo": n_prev.get(k),
                    "alcanza_el_minimo_de_casos_del_ine": (
                        bool(n_ult[k] >= MIN_CASOS_INE) if k in n_ult else None),
                }
                for k, v in ram_ult.items() if v is not None
            },
            "casos_muestrales_por_ano": {
                str(a): dict(sorted(d.items()))
                for a, d in sorted(casos.items()) if a >= desde_rama
            },
        }
        suma_ram = sum(v for v in ram_ult.values() if v is not None)
        suma_ram_prev = (sum(v for v in ram_prev.values() if v is not None)
                         if ram_prev else None)
        sin_rama = total_o - suma_ram if total_o is not None else None
        sin_rama_prev = (prev["o"] - suma_ram_prev
                         if (prev and suma_ram_prev) else None)
        rama["_cobertura"] = {
            "nota": "Las 21 secciones no suman el total de ocupados: hay casos sin rama "
                    "declarada. Para cuadrar la variación por rama con la nacional hay que "
                    "incluir la variación del residuo.",
            "suma_ramas": _round(suma_ram),
            "ocupados": _round(total_o),
            "sin_rama_declarada": _round(sin_rama),
            "sin_rama_declarada_previo": _round(sin_rama_prev),
            "delta_sin_rama_declarada": (_round(sin_rama - sin_rama_prev)
                                         if sin_rama_prev is not None else None),
            "casos_sin_rama_declarada": n_ult.get("sin_seccion_declarada"),
            "casos_sin_rama_declarada_previo": n_prev.get("sin_seccion_declarada"),
        }

    # Educación: nivel alcanzado por los ocupados + desglose de superior + desajuste.
    def _bloque(dic_ult, dic_prev):
        return {k: _comp_entry(v, (dic_prev or {}).get(k)) for k, v in dic_ult.items()}

    educacion = {
        "por_nivel": _bloque(ult["educacion"], prev["educacion"] if prev else None),
        "superior_por_tipo": _bloque(ult["educacion_superior"],
                                     prev["educacion_superior"] if prev else None),
        "desajuste": _bloque(ult["desajuste_educativo"],
                             prev["desajuste_educativo"] if prev else None),
    }
    # % de ocupados con educación superior que trabaja en un puesto NO de alta calificación.
    def _tasa_desajuste(d):
        sup = d.get("sup_en_puesto_alta_calificacion")
        noa = d.get("sup_en_puesto_no_alta_calificacion")
        return 100 * noa / (sup + noa) if sup and noa else None

    t_act = _tasa_desajuste(ult["desajuste_educativo"])
    t_prev = _tasa_desajuste(prev["desajuste_educativo"]) if prev else None
    educacion["tasa_desajuste"] = {
        "definicion": "% de los ocupados con educación superior completa que trabaja en un "
                      "puesto que NO es de alta calificación (CIUO).",
        "valor": _round(t_act, 2),
        "delta_pp": _round(t_act - t_prev, 2) if (t_act and t_prev) else None,
    }
    # Los niveles no cierran contra el total: se explicita el residuo sin dato.
    suma_niv = sum(v for v in ult["educacion"].values() if v is not None)
    residuo = ult["o"] - suma_niv
    residuo_prev = None
    if prev:
        residuo_prev = prev["o"] - sum(v for v in prev["educacion"].values() if v is not None)
    educacion["_cobertura"] = {
        "suma_niveles": _round(suma_niv),
        "ocupados": _round(ult["o"]),
        "sin_dato_de_nivel": _round(residuo),
        # Se expone el residuo del año previo y su variación para que la suma de las
        # variaciones por nivel se pueda cuadrar exactamente con la variación nacional.
        "sin_dato_de_nivel_previo": _round(residuo_prev),
        "delta_sin_dato_de_nivel": _round(residuo - residuo_prev) if residuo_prev is not None else None,
    }

    # Jornada: distribución de horas habituales + jornada parcial.
    j_ult, j_prev = ult["jornada"], (prev["jornada"] if prev else None)
    jornada = {
        "tramos": {
            k: _comp_entry(v, (j_prev or {}).get("tramos", {}).get(k))
            for k, v in j_ult["tramos"].items()
        },
        "promedio_horas_habituales": {
            "valor": j_ult["promedio_horas_habituales"],
            "delta": (_round(j_ult["promedio_horas_habituales"]
                             - j_prev["promedio_horas_habituales"], 2)
                      if j_prev and j_prev["promedio_horas_habituales"] else None),
        },
        "parcial": {
            "involuntario": _comp_entry(j_ult["parcial_involuntario"],
                                        j_prev["parcial_involuntario"] if j_prev else None),
            "voluntario": _comp_entry(j_ult["parcial_voluntario"],
                                      j_prev["parcial_voluntario"] if j_prev else None),
        },
        "contexto_legal": {
            "ley": "Ley 21.561 (2023): reduce la jornada máxima de 45 h a 40 h por fases.",
            "fases": {"44_h": "2024-04-26", "42_h": "2026-04-26", "40_h": "2028-04-26"},
            "nota": _nota_jornada_legal(ult["ano"], ult["mes_central"]),
        },
    }
    suma_tramos = sum(v for v in j_ult["tramos"].values() if v is not None)
    no_declaran = ult["o"] - (j_ult["o_declaran_horas"] or 0)
    no_declaran_prev = (prev["o"] - (j_prev["o_declaran_horas"] or 0)) if j_prev else None
    jornada["_cobertura"] = {
        "suma_tramos": _round(suma_tramos),
        "o_declaran_horas": j_ult["o_declaran_horas"],
        "ocupados": _round(ult["o"]),
        "no_declaran_horas": _round(no_declaran),
        "no_declaran_horas_previo": _round(no_declaran_prev),
        "delta_no_declaran_horas": (_round(no_declaran - no_declaran_prev)
                                    if no_declaran_prev is not None else None),
    }

    # Subutilización: tasas con su Δ en pp + componentes con su Δ absoluta.
    s_ult = ult["subutilizacion"]
    s_prev = prev["subutilizacion"] if prev else None
    # Cada etiqueta declara sobre qué se construye la tasa. SU1 NO es la TD: le suma los
    # iniciadores disponibles (al numerador y al denominador), por eso es algo mayor.
    ETIQ_SU = {
        "su1": "SU1 · TD + iniciadores disponibles",
        "su2": "SU2 · SU1 + subempleo por horas",
        "su3": "SU3 · SU1 + fuerza de trabajo potencial",
        "su4": "SU4 · SU1 + subempleo por horas + potencial",
        "tpl": "Presión laboral · SU1 + ocupados que buscan otro empleo",
    }
    subutilizacion = {
        "nota": "Indicadores OIT de subutilización. SU1 es la desocupación ampliada con "
                "iniciadores disponibles, por lo que es algo mayor que la TD. Cada nivel "
                "agrega un grupo distinto de personas subutilizadas.",
        "tasas": {
            k: {
                "etiqueta": ETIQ_SU.get(k, k),
                "valor": v,
                "delta_pp": (_round(v - s_prev["tasas"][k], 2)
                             if s_prev and s_prev["tasas"].get(k) is not None else None),
            }
            for k, v in s_ult["tasas"].items()
        },
        "componentes": {
            k: _comp_entry(v, (s_prev or {}).get("componentes", {}).get(k))
            for k, v in s_ult["componentes"].items() if v is not None
        },
        "referencia_td": {"valor": nac["td"], "delta_pp": nac["delta_yoy"].get("delta_pp_td")},
    }

    # Ocupación por grupo CIUO-08.
    ocupacion = None
    if ult.get("ocupacion_ciuo08"):
        o_ult = ult["ocupacion_ciuo08"]
        o_prev = prev.get("ocupacion_ciuo08") if prev else None
        ocupacion = {
            "clasificacion": "CIUO-08",
            "serie_valida_desde": CIUO08_DESDE,
            "nota_quiebre": "La ENE usó CIUO-88 hasta 2018 y CIUO-08 desde 2017. Las series "
                            "por grupo ocupacional NO son comparables a través de ese corte; "
                            f"este bloque solo se emite desde {CIUO08_DESDE}.",
            "grupos": {
                k: {"etiqueta": CIUO08_ETIQUETA[k],
                    **_comp_entry(v, (o_prev or {}).get(k))}
                for k, v in o_ult.items()
            },
        }
        alta_a = sum(o_ult[k] for k in CIUO08_ALTA if o_ult.get(k) is not None)
        alta_p = (sum(o_prev[k] for k in CIUO08_ALTA if o_prev.get(k) is not None)
                  if o_prev else None)
        ocupacion["_agregados"] = {
            "alta_calificacion_g1_g3": {
                "nota": "Suma de G1-G3: es el mismo agregado que usa el desajuste educativo.",
                **_comp_entry(alta_a, alta_p),
            }
        }

    return {
        "release": release,
        "generado": generado,
        "fuente_metodologia": "conocimiento/metodologia.md",
        "periodo": {
            "ano": ult["ano"],
            "mes_central": ult["mes_central"],
            "trimestre": ult["trimestre"],
            "etiqueta": f"{MESES_CENTRALES[ult['mes_central']][1]} {ult['ano']}",
            "comparacion": f"{MESES_CENTRALES[ult['mes_central']][0]} {ult['ano'] - 1}",
        },
        "nacional": nac,
        "composicion_ocupados": composicion,
        "ciso18": ciso18,
        "composicion_desocupados": desocupados,
        "vinculo_contractual": contrato,
        "rama_actividad": rama,
        "formalidad": formalidad,
        "educacion": educacion,
        "subutilizacion": subutilizacion,
        "jornada": jornada,
        "ocupacion_ciuo08": ocupacion,
        "cortes": cortes_snap,
    }


TASAS = {"td", "tp", "to"}
INDS_TENDENCIA = ("td", "tp", "to", "o", "ft", "do")


def descriptor_serie(vals):
    """Descriptor de tendencia de una serie [(ano, valor), ...] ya ordenada y sin None.

    Incluye referencias (primero/último/hace 1 y 5 años/máximo/mínimo), la dirección del
    último año, y el cambio de largo plazo (primer → último año), en pp para tasas o en
    absoluto + % para stocks. `es_tasa` se infiere del nombre del indicador afuera.
    """
    if len(vals) < 2:
        return None
    anos, xs = zip(*vals)
    imax, imin = int(np.argmax(xs)), int(np.argmin(xs))
    return {
        "primero": {"ano": anos[0], "valor": xs[0]},
        "ultimo": {"ano": anos[-1], "valor": xs[-1]},
        "hace_1_ano": {"ano": anos[-2], "valor": xs[-2]},
        "hace_5_anos": ({"ano": anos[-6], "valor": xs[-6]} if len(xs) >= 6 else None),
        "maximo": {"ano": anos[imax], "valor": xs[imax]},
        "minimo": {"ano": anos[imin], "valor": xs[imin]},
        "direccion_1_ano": ("sube" if xs[-1] > xs[-2] else "baja" if xs[-1] < xs[-2] else "estable"),
        "_anos": (anos[0], anos[-1], xs[0], xs[-1]),
    }


def _con_cambio_largo_plazo(desc, es_tasa):
    a0, a1, x0, x1 = desc.pop("_anos")
    clp = {"desde": a0, "hasta": a1}
    if es_tasa:
        clp["delta_pp"] = _round(x1 - x0, 2)
    else:
        clp["delta"] = _round(x1 - x0)
        clp["delta_rel"] = _round(100 * (x1 / x0 - 1), 2) if x0 else None
    desc["cambio_largo_plazo"] = clp
    return desc


def _descriptores_de(serie_dicts):
    """Aplica descriptor_serie a cada indicador de una lista de dicts {ano, td, tp, ...}."""
    out = {}
    for ind in INDS_TENDENCIA:
        vals = [(d["ano"], d[ind]) for d in serie_dicts if d.get(ind) is not None]
        desc = descriptor_serie(vals)
        if desc:
            out[ind] = _con_cambio_largo_plazo(desc, ind in TASAS)
    return out


def build_tendencias(serie_nac):
    """Descriptores de tendencia de la serie nacional para el mes central del último release."""
    mc = serie_nac[-1]["mes_central"]
    serie = [f for f in serie_nac if f["mes_central"] == mc]
    return {
        "nota": f"Serie nacional del mes central {mc} ({MESES_CENTRALES[mc][0]}), año contra año.",
        "mes_central": mc,
        "indicadores": _descriptores_de(serie),
    }


def build_tendencias_cortes(cortes):
    """Descriptores de tendencia por grupo de cada corte (sexo/edad/región/nacionalidad)."""
    out = {}
    for dim, obj in cortes.items():
        grupos = {clave: _descriptores_de(serie) for clave, serie in obj["grupos"].items()}
        out[dim] = {"etiqueta_dim": obj["etiqueta_dim"], "grupos": grupos}
    return out


# --------------------------------------------------------------------------
# 5. DESCOMPOSICIÓN COMPOSICIÓN / INTRA-GRUPO (shift-share)
# --------------------------------------------------------------------------
# Una tasa nacional es el promedio ponderado de las tasas de sus grupos, con pesos
# iguales a la participación de cada grupo en el denominador. Cuando la tasa nacional
# se mueve, hay dos razones posibles y conviene no confundirlas:
#
#   · CAMBIÓ QUIÉN COMPONE la población (más adultos mayores, más población extranjera);
#   · CAMBIÓ LA SITUACIÓN DENTRO de cada grupo.
#
# Se usa la descomposición simétrica (pesos y tasas promediados entre los dos años), que
# es EXACTA: composición + intra = variación total, sin residuo. Demostración:
#   Σ Δw·(r₀+r₁)/2 + Σ (w₀+w₁)/2·Δr = Σ w₁r₁ − Σ w₀r₀
# La alternativa asimétrica (pesos del año base) deja un término de interacción que hay
# que repartir a mano, y repartirlo es una decisión que nadie podría auditar después.
#
# ⚠ Los cortes son de UNA dimensión. La descomposición por edad no controla por sexo ni al
# revés: son lentes alternativos sobre el mismo cambio, no sumandos de una partición común.
TASAS_DESCOMPONIBLES = {
    # tasa: (numerador, denominador, qué es el ponderador)
    "td": ("do", "ft", "participación del grupo en la fuerza de trabajo"),
    "tp": ("ft", "pet", "participación del grupo en la población en edad de trabajar"),
    "to": ("o", "pet", "participación del grupo en la población en edad de trabajar"),
}


def _descomponer(grupos: dict, ano0: int, ano1: int, num: str, den: str):
    """Shift-share simétrico de una tasa entre dos años. Devuelve None si falta un año."""
    filas = {}
    for clave, serie in grupos.items():
        f0 = next((x for x in serie if x["ano"] == ano0), None)
        f1 = next((x for x in serie if x["ano"] == ano1), None)
        if not f0 or not f1 or not f0.get(den) or not f1.get(den):
            return None
        filas[clave] = (f0, f1)

    tot0 = sum(f0[den] for f0, _ in filas.values())
    tot1 = sum(f1[den] for _, f1 in filas.values())
    if not tot0 or not tot1:
        return None

    tasa0 = 100 * sum(f0[num] for f0, _ in filas.values()) / tot0
    tasa1 = 100 * sum(f1[num] for _, f1 in filas.values()) / tot1
    # Tasa nacional promedio de los dos años: CENTRA el aporte de composición de cada grupo.
    # Sin centrar, el aporte por grupo es Δpeso × tasa del grupo, y eso NO se puede leer solo:
    # como los pesos suman 1 en los dos años, Σ Δpeso = 0, y el signo de cada término queda
    # dictado por el nivel de la tasa del grupo en vez de por su posición respecto del país.
    # El caso que lo delató: entre 2010 y 2026 los jóvenes 15-24 pasan de 21,67 % a 15,19 % de
    # la PET y su tasa de ocupación es la más baja de todas; sin centrar su aporte sale −1,69 pp,
    # que leído solo dice «la caída del peso juvenil bajó la ocupación nacional», y es al revés.
    # Centrado da +1,91 pp: menos peso en el grupo de tasa más baja EMPUJA la tasa nacional
    # hacia arriba. El total no cambia — Σ Δpeso × tasa_media_nacional = 0 — así que centrar
    # arregla la lectura por grupo sin tocar la aritmética del agregado.
    tasa_media = (tasa0 + tasa1) / 2

    comp_total, intra_total, detalle = 0.0, 0.0, []
    for clave, (f0, f1) in filas.items():
        w0, w1 = f0[den] / tot0, f1[den] / tot1
        r0, r1 = 100 * f0[num] / f0[den], 100 * f1[num] / f1[den]
        comp = (w1 - w0) * ((r0 + r1) / 2 - tasa_media)
        intra = (w0 + w1) / 2 * (r1 - r0)
        comp_total += comp
        intra_total += intra
        detalle.append({
            "clave": clave,
            "peso_desde_pct": _round(100 * w0, 2),
            "peso_hasta_pct": _round(100 * w1, 2),
            "tasa_desde": _round(r0, 2),
            "tasa_hasta": _round(r1, 2),
            "aporte_composicion_pp": _round(comp, 3),
            "aporte_intra_pp": _round(intra, 3),
        })
    detalle.sort(key=lambda d: abs(d["aporte_intra_pp"] + d["aporte_composicion_pp"]), reverse=True)
    return {
        "tasa_desde": _round(tasa0, 2),
        "tasa_hasta": _round(tasa1, 2),
        "delta_pp": _round(tasa1 - tasa0, 2),
        "efecto_composicion_pp": _round(comp_total, 3),
        "efecto_intra_pp": _round(intra_total, 3),
        "residuo_pp": _round((tasa1 - tasa0) - (comp_total + intra_total), 6),
        "grupos": detalle,
    }


def build_descomposicion(cortes: dict, serie_nac: list, mes_central: int):
    ult = serie_nac[-1]["ano"]
    horizontes = [
        (ult - 1, ult, "último año"),
        (2019, ult, "contra el último trimestre previo a la pandemia"),
        (serie_nac[0]["ano"], ult, "toda la serie"),
    ]
    salida = []
    for ano0, ano1, etiqueta in horizontes:
        if ano0 >= ano1:
            continue
        tasas = {}
        for tasa, (num, den, pond) in TASAS_DESCOMPONIBLES.items():
            dims = {}
            for dim, obj in cortes.items():
                d = _descomponer(obj["grupos"], ano0, ano1, num, den)
                if d:
                    dims[dim] = {"etiqueta_dim": obj["etiqueta_dim"], **d}
            if dims:
                tasas[tasa] = {"ponderador": pond, "dimensiones": dims}
        if tasas:
            salida.append({"desde": ano0, "hasta": ano1, "etiqueta": etiqueta, "tasas": tasas})
    return {
        "mes_central": mes_central,
        "nota": (
            "Separa cuánto del movimiento de una tasa nacional viene de que cambió la "
            "composición de la población y cuánto de que cambió la situación dentro de cada "
            "grupo. Es aritmética exacta sobre los cortes publicados: composición + intra = "
            "variación total, con residuo 0. No establece causas."
        ),
        "metodo": (
            "Descomposición simétrica (shift-share): el aporte de composición de cada grupo es "
            "Δpeso × (tasa promedio del grupo − tasa promedio nacional), y el aporte intra-grupo "
            "es peso promedio × Δtasa del grupo. La suma sobre los grupos reproduce exactamente "
            "la variación de la tasa nacional. El aporte de composición va CENTRADO en la tasa "
            "nacional: sin centrar, el signo de cada grupo lo dicta el nivel de su tasa y no su "
            "posición respecto del país, y el número por grupo se lee al revés (los pesos suman "
            "1 en los dos años, así que Σ Δpeso = 0 y centrar no altera el total)."
        ),
        "advertencias": [
            "Los cortes son de UNA dimensión: la descomposición por edad no controla por sexo "
            "ni al revés. Cada dimensión es un lente alternativo sobre el mismo cambio, no un "
            "sumando de una partición común.",
            "Un aporte grande de composición no dice que la composición sea la causa: dice que, "
            "con las tasas de cada grupo congeladas, el solo cambio de pesos habría movido la "
            "tasa nacional en esa magnitud.",
            "Los grupos con n muestral chico (ver `n` en series-cortes.json) aportan aritmética "
            "frágil: el error muestral de su tasa viaja al aporte.",
        ],
        "horizontes": salida,
    }


# --------------------------------------------------------------------------
# 6. FLUJOS — la misma persona doce meses después
# --------------------------------------------------------------------------
# `idrph` identifica a la misma persona entre trimestres, así que el panel rotativo
# de la ENE permite seguirla. Comprobado, no supuesto: en el enlace JAS 2025 → JAS
# 2026 coinciden el sexo en 99,75 % de los casos, la región en 99,98 % y la edad
# avanza 0 a 2 años en 98,69 %. Y los pares comparten TODOS el mes de entrevista,
# así que el intervalo es exactamente doce meses, no «alrededor de un año».
#
# ESTO NO ES UNA ESTIMACIÓN POBLACIONAL Y NO PUEDE PRESENTARSE COMO TAL:
#   · `fact_cal` es un ponderador transversal, diseñado para representar a la
#     población en UN trimestre, no para la submuestra que permanece doce meses.
#     Se publican las dos versiones —sin ponderar y ponderando por el factor del
#     año base— para que la distancia entre ambas quede a la vista.
#   · la permanencia es de ~26 % y NO es aleatoria: el bloque `sesgo_de_permanencia`
#     mide su dirección comparando los indicadores del año base en la submuestra
#     enlazada contra la muestra completa del mismo año. El sesgo tiene signo
#     constante en los dieciséis pares: la submuestra SUBESTIMA la desocupación.
#     Esa es la corrección que el lector tiene que tener en mente, y por eso va
#     pegada a cada par en vez de en una nota al pie.
#   · el par 2019-2020 NO es enlazable: 3 personas de 86.031. La pandemia cortó el
#     panel. No hay transición que cruce el shock y se declara en `no_derivable`.
ESTADOS = {1: "ocupado", 2: "desocupado", 3: "fuera_de_la_fuerza_de_trabajo"}
MIN_ENLACES = 1000  # bajo este umbral no se publica matriz: el error la haría ilegible


def _transiciones(par, col_peso=None):
    """Matriz de transición: proporciones por fila (estado de origen)."""
    out = {}
    for cod, nombre in ESTADOS.items():
        fila = par[par.activ0 == cod]
        if not len(fila):
            continue
        n = len(fila)
        w = fila[col_peso].sum() if col_peso else n
        destinos = {}
        for cod1, nombre1 in ESTADOS.items():
            sel = fila[fila.activ1 == cod1]
            destinos[f"a_{nombre1}"] = _round(
                100 * ((sel[col_peso].sum() if col_peso else len(sel)) / w), 2) if w else None
        out[nombre] = {"n": n, **destinos}
    return out


def _flujos_por_edad(base_ano, par):
    """Matriz de transición por tramo de edad, con el error bajo el diseño muestral.

    El tramo es el del AÑO BASE: se sigue a la misma persona, así que la cohorte no se
    redefine a mitad del intervalo —quien tenía 24 al salir sigue contando en 15-24
    aunque cumpla 25 por el camino—. Sin eso, el flujo y su denominador describirían
    poblaciones distintas.

    La precisión se estima sobre la muestra COMPLETA del año base: el enlace y el tramo
    entran como VARIABLES que valen cero fuera del dominio, no subseteando la muestra.
    Subsetear subestima la varianza, y es el error clásico al estimar por dominio (ver
    la sección 7, de donde vienen `_razon_con_error` y `MIN_CASOS_INE`).

    Lo que ese intervalo cubre es el MUESTREO dentro de la submuestra enlazada. NO cubre
    el sesgo de permanencia: ése tiene signo, se mide en `sesgo_de_permanencia` y no
    lleva intervalo porque no es varianza.
    """
    b = base_ano.copy()
    # `idrph` es único dentro de un año (comprobado), así que el enlace es 1 a 1.
    b["activ1"] = pd.to_numeric(b["idrph"].map(par.set_index("idrph")["activ1"]),
                                errors="coerce")
    tr = _bin_edad(b).fillna("").astype(str).to_numpy()
    orig = b["activ"].to_numpy()
    dst = b["activ1"].to_numpy(dtype=float)        # NaN en quien no permanece
    fact = b["fact_cal"].to_numpy(dtype=float)
    salida = []
    for _, _, lab in GRUPOS_EDAD:
        en_tramo = (tr == lab)
        filas = {}
        for cod, nombre in ESTADOS.items():
            den = en_tramo & (orig == cod) & ~np.isnan(dst)
            n = int(den.sum())
            if not n:
                continue
            w = fact * den
            sp, pond, prec = {}, {}, {}
            for cod1, nombre1 in ESTADOS.items():
                hit = den & (dst == cod1)
                clave = f"a_{nombre1}"
                sp[clave] = _round(100 * int(hit.sum()) / n, 2)
                pond[clave] = _round(100 * w[hit].sum() / w.sum(), 2) if w.sum() else None
                p = _razon_con_error(b, hit.astype(float), den.astype(float))
                if p:
                    prec[clave] = {k: p[k] for k in
                                   ("se_pp", "ic95_pp", "margen_pp", "cv_pct", "gl", "fiabilidad")}
            filas[nombre] = {
                "n": n,
                # El umbral de casos del INE vale también en los pares sin variable de
                # diseño, donde no hay intervalo que avise: una fila bajo el mínimo NO se
                # lee, y se publica con el aviso puesto en vez de esconderla.
                "alcanza_el_minimo_de_casos_del_ine": bool(n >= MIN_CASOS_INE),
                "sin_ponderar": sp,
                "ponderado_por_factor_del_ano_base": pond,
                "precision": prec or None,
            }
        if filas:
            salida.append({"tramo": lab, "origen": filas})
    return salida


def build_flujos(micro, mes_central: int):
    m = micro[micro["edad"] >= 15].copy()
    m["ano_trimestre"] = m["ano_trimestre"].astype(int)
    anos = sorted(int(x) for x in m["ano_trimestre"].unique())
    pares, no_derivable = [], {}

    for y0, y1 in zip(anos, anos[1:]):
        a = m[m.ano_trimestre == y0]
        b = m[m.ano_trimestre == y1]
        par = a.merge(b, on="idrph", suffixes=("0", "1"))
        n_base, n_enl = len(a), len(par)

        def _ind(d, suf="", peso=None):
            w = d[peso] if peso else pd.Series(1.0, index=d.index)
            pet = w.sum()
            o = w[d["activ" + suf] == 1].sum()
            do = w[d["activ" + suf] == 2].sum()
            ft = o + do
            return (_round(100 * o / pet, 2) if pet else None,
                    _round(100 * do / ft, 2) if ft else None)

        to_f, td_f = _ind(a)
        enlace = {
            "n_muestra_base": n_base,
            "n_enlazados": n_enl,
            "pct_permanencia": _round(100 * n_enl / n_base, 1) if n_base else None,
            "intervalo": "exactamente 12 meses (todos los pares comparten mes de entrevista)",
        }
        if n_enl < MIN_ENLACES:
            no_derivable[f"{y0}-{y1}"] = (
                f"No enlazable: {n_enl} personas de {n_base:,} en la muestra base. Sin "
                f"transiciones para este par.".replace(",", ".")
            )
            pares.append({"desde": y0, "hasta": y1, "enlace": enlace,
                          "sesgo_de_permanencia": None, "transiciones": None})
            continue

        to_e, td_e = _ind(par, "0")
        pares.append({
            "desde": y0,
            "hasta": y1,
            "enlace": enlace,
            "sesgo_de_permanencia": {
                "nota": ("Indicadores del AÑO BASE calculados sobre la submuestra que "
                         "permanece, contra la muestra completa del mismo año. La diferencia "
                         "es la dirección del sesgo de permanencia, no una corrección "
                         "aplicable: no se puede restar de las transiciones."),
                "to_muestra_completa": to_f, "to_enlazados": to_e,
                "sesgo_to_pp": _round(to_e - to_f, 2) if (to_e and to_f) else None,
                "td_muestra_completa": td_f, "td_enlazados": td_e,
                "sesgo_td_pp": _round(td_e - td_f, 2) if (td_e and td_f) else None,
            },
            "transiciones": {
                "nota": ("Proporciones por fila dentro de la submuestra enlazada. NO son "
                         "estimaciones poblacionales."),
                "sin_ponderar": _transiciones(par),
                "ponderado_por_factor_del_ano_base": _transiciones(par, "fact_cal0"),
            },
            "entre_los_que_siguen_ocupados": _sigue_ocupado(par),
            "por_edad_del_ano_base": _flujos_por_edad(a, par),
        })

    return {
        "mes_central": mes_central,
        "nota": ("Transiciones de la MISMA persona a doce meses, enlazada por `idrph` en el "
                 "panel rotativo de la ENE. Mide flujos de personas, no diferencias entre dos "
                 "fotos agregadas. No es una estimación poblacional: ver advertencias."),
        "metodo": ("Para cada par de años consecutivos del mes central, se enlazan por `idrph` "
                   "las personas de 15 años o más presentes en los dos años y se tabula el "
                   "estado de actividad en t contra t+12. Todos los pares comparten mes de "
                   "entrevista, así que el intervalo es exactamente doce meses."),
        "advertencias": [
            "`fact_cal` es un ponderador TRANSVERSAL: representa a la población en un "
            "trimestre, no a la submuestra que permanece doce meses. Por eso las matrices se "
            "publican sin ponderar y ponderadas, y ninguna de las dos es un nivel poblacional.",
            "La permanencia ronda el 26 % y no es aleatoria. El bloque `sesgo_de_permanencia` "
            "lo mide: la submuestra enlazada SUBESTIMA la desocupación del año base en todos "
            "los pares. Cualquier lectura de las transiciones tiene que cargar con eso.",
            "Las transiciones describen qué pasó con esas personas, no por qué. Un flujo de "
            "ocupado a fuera de la fuerza de trabajo no dice si fue desaliento, estudio, "
            "cuidado o jubilación: eso no es derivable de esta capa.",
            "El enlace se verificó por coherencia de sexo, región y edad (99,75 %, 99,98 % y "
            "98,69 % en el par más reciente). Un residuo de enlaces falsos es inevitable.",
            "El corte por edad parte las mismas 21 mil personas en dieciocho filas, así que "
            "las celdas quedan chicas: la de los desocupados de un tramo ronda las decenas. "
            "Antes de comparar dos tramos hay que mirar el intervalo de `precision` y el "
            "aviso de casos mínimos; la diferencia que no los pasa no es un hallazgo.",
        ],
        "corte_por_edad": {
            "donde": "`pares[].por_edad_del_ano_base`",
            "nota": ("La misma matriz de transición, abierta por tramo de edad del AÑO BASE: "
                     "se sigue a la misma persona, así que la cohorte no se redefine a mitad "
                     "del intervalo. Las filas de cada tramo suman 100 % hacia los tres "
                     "destinos; los tramos NO suman entre sí."),
            "precision": ("`precision` trae el error bajo el diseño muestral real de la ENE "
                          "—estratos y conglomerados—, estimado sobre la muestra completa del "
                          "año base con el tramo y el enlace como variables de dominio. Cubre "
                          "el MUESTREO dentro de la submuestra enlazada y nada más. Viene "
                          "nula en los pares cuyo año base es anterior a 2020, que no traen "
                          "la variable de conglomerado."),
            "minimo_de_casos": (f"`alcanza_el_minimo_de_casos_del_ine` es falso bajo "
                                f"{MIN_CASOS_INE} casos, el umbral del propio INE. Esas filas "
                                f"se publican con el aviso puesto, no escondidas: el `n` está "
                                f"a la vista para que se lea como lo que es."),
        },
        "no_derivable": no_derivable,
        "pares": pares,
    }


def _sigue_ocupado(par):
    """Qué cambió para quienes están ocupados en los dos años."""
    oo = par[(par.activ0 == 1) & (par.activ1 == 1)]
    if not len(oo):
        return None
    out = {"n": len(oo)}
    if "categoria_ocupacion0" in oo.columns:
        cambio = (oo.categoria_ocupacion0 != oo.categoria_ocupacion1) & \
                 oo.categoria_ocupacion0.notna() & oo.categoria_ocupacion1.notna()
        base = (oo.categoria_ocupacion0.notna() & oo.categoria_ocupacion1.notna()).sum()
        out["cambio_de_categoria_ocupacional_pct"] = (
            _round(100 * cambio.sum() / base, 2) if base else None)
    if "ocup_form0" in oo.columns:
        val = oo[oo.ocup_form0.isin([1, 2]) & oo.ocup_form1.isin([1, 2])]
        if "ocup_form_def0" in val.columns and len(val):
            # Formal → informal entre dos definiciones distintas no es una transición.
            misma = val[val.ocup_form_def0 == val.ocup_form_def1]
            if not len(misma):
                out["formalidad"] = {"no_derivable": NO_DERIVABLE_QUIEBRE_FORMALIDAD}
            val = misma
        if len(val):
            out["formalidad"] = {
                "n": len(val),
                "formal_a_informal_pct": _round(
                    100 * len(val[(val.ocup_form0 == 1) & (val.ocup_form1 == 2)]) / len(val), 2),
                "informal_a_formal_pct": _round(
                    100 * len(val[(val.ocup_form0 == 2) & (val.ocup_form1 == 1)]) / len(val), 2),
                "sigue_informal_pct": _round(
                    100 * len(val[(val.ocup_form0 == 2) & (val.ocup_form1 == 2)]) / len(val), 2),
            }
    return out


# --------------------------------------------------------------------------
# 6-bis. FLUJOS A TRES MESES — el desfase más corto que el panel permite
# --------------------------------------------------------------------------
# El panel rotativo de la ENE vuelve a entrevistar a la misma persona CADA TRES MESES,
# seis veces, cubriendo quince meses. Medido sobre las entrevistas de 2022 a 2026, con
# el reenlace de la misma `idrph` de 15 años o más:
#
#     desfase      1 m      2 m      3 m      6 m      9 m     12 m     15 m     18 m
#     reenlace    0,0 %    0,0 %   67,6 %   50,7 %   36,6 %   23,9 %   11,8 %    0,0 %
#
# Los dos ceros del principio son la razón por la que NO EXISTE un flujo mes a mes:
# nadie es entrevistado dos veces con uno o dos meses de diferencia, así que la
# variación entre dos trimestres móviles vecinos no se puede abrir en entradas y
# salidas. No es un hueco de esta capa ni de los microdatos públicos: es el diseño de
# la encuesta, y conviene decirlo así cuando lo pregunten. El cero del final es el otro
# extremo: nadie permanece más de quince meses.
#
# Lo que sí permite el panel, y esta capa no estaba usando, es el desfase de TRES
# meses. Vale la pena por dos razones:
#   · la submuestra enlazada es casi el triple de la del par anual (~58 mil contra ~21
#     mil), así que aguanta cortes que a doce meses quedan en decenas de casos;
#   · es el único horizonte que habla del trimestre recién publicado y no del año.
#
# Hereda ÍNTEGRAS las advertencias del par a doce meses —`fact_cal` es transversal, la
# permanencia no es aleatoria, nada de esto es un nivel poblacional— y agrega una
# propia: a tres meses cae menos gente, así que el sesgo de permanencia es MENOR, pero
# no desaparece ni cambia de signo. Se mide en cada par, igual que allá.

# Categoría ocupacional CISE-93 por código de `categoria_ocupacion`. Los códigos 5 y 6
# —servicio doméstico puertas afuera y puertas adentro— se fusionan, como en el resto
# de la capa (ver CATEGORIA_COLS).
CATEGORIA_CISE = {
    1: "empleador",
    2: "cuenta_propia",
    3: "asalariado_sector_privado",
    4: "asalariado_sector_publico",
    5: "servicio_domestico",
    6: "servicio_domestico",
    7: "familiar_no_remunerado",
}


def _perfil_ocupados(d, suf, col_peso=None):
    """Composición de un grupo de ocupados: categoría ocupacional y formalidad, en %.

    `suf` dice de qué extremo del enlace se lee el empleo: "1" es el empleo de llegada,
    que es el que interesa para quien acaba de entrar.
    """
    if not len(d):
        return None
    w = d[col_peso] if col_peso else pd.Series(1.0, index=d.index)
    tot = w.sum()
    serie = d["categoria_ocupacion" + suf].map(CATEGORIA_CISE)
    cat = {}
    for nombre in dict.fromkeys(CATEGORIA_CISE.values()):
        cat[nombre] = _round(100 * w[serie == nombre].sum() / tot, 2) if tot else None
    val = d[d["ocup_form" + suf].isin([1, 2])]
    wv = val[col_peso] if col_peso else pd.Series(1.0, index=val.index)
    tv = wv.sum()
    return {
        "categoria_pct": cat,
        "sin_categoria_declarada_pct": _round(100 * w[serie.isna()].sum() / tot, 2) if tot else None,
        "informalidad_pct": (_round(100 * wv[val["ocup_form" + suf] == 2].sum() / tv, 2)
                             if tv else None),
        "n_con_formalidad_declarada": len(val),
    }


def _entran_al_empleo(par):
    """Quiénes ENTRAN al empleo y en qué se diferencian de quienes ya estaban en él.

    Es la pregunta que la variación agregada no puede responder. El saldo neto de
    ocupados que publica el boletín es la resta de dos flujos brutos mucho mayores —a
    tres meses, del orden del 11 % del stock en cada dirección— y no dice nada sobre
    quién entró. Esto sí, con la salvedad de siempre: son proporciones DENTRO de la
    submuestra enlazada, nunca un número de personas.

    El contraste con `perfil_de_los_que_siguen_ocupados` es la parte que se lee: una
    composición de entrantes solo significa algo contra la del empleo que ya existía.
    """
    ent = par[(par.activ0 != 1) & (par.activ1 == 1)]
    sal = par[(par.activ0 == 1) & (par.activ1 != 1)]
    sig = par[(par.activ0 == 1) & (par.activ1 == 1)]
    stock = int((par.activ0 == 1).sum())
    if not len(ent) or not stock:
        return None
    return {
        "nota": ("Proporciones dentro de la submuestra enlazada. El saldo neto de ocupados "
                 "es la resta de dos flujos brutos mucho mayores: el `flujo_bruto_sobre_el_"
                 "stock_ocupado_pct` lo pone a escala. Nada de esto se puede citar como un "
                 "número de personas."),
        "n_entran": len(ent),
        "n_salen": len(sal),
        "n_siguen_ocupados": len(sig),
        "flujo_bruto_sobre_el_stock_ocupado_pct": {
            "entradas": _round(100 * len(ent) / stock, 2),
            "salidas": _round(100 * len(sal) / stock, 2),
            "saldo": _round(100 * (len(ent) - len(sal)) / stock, 2),
        },
        "origen_de_los_que_entran_pct": {
            "desde_desocupado": _round(100 * float((ent.activ0 == 2).mean()), 2),
            "desde_fuera_de_la_fuerza_de_trabajo": _round(100 * float((ent.activ0 == 3).mean()), 2),
        },
        "perfil_de_los_que_entran": {
            "sin_ponderar": _perfil_ocupados(ent, "1"),
            "ponderado_por_factor_del_periodo_base": _perfil_ocupados(ent, "1", "fact_cal0"),
        },
        "perfil_de_los_que_siguen_ocupados": {
            "sin_ponderar": _perfil_ocupados(sig, "1"),
            "ponderado_por_factor_del_periodo_base": _perfil_ocupados(sig, "1", "fact_cal0"),
        },
    }


def _prep_panel(d):
    """Microdatos a nivel de ENTREVISTA, con el mes de entrevista en meses absolutos.

    Un trimestre móvil contiene TRES meses de entrevista, y una misma entrevista aparece
    en los tres trimestres móviles que la contienen. Por eso el enlace se hace sobre
    (`idrph`, mes de entrevista) y no sobre el trimestre: confundirlos convierte una
    observación en tres.
    """
    d = d[d["edad"] >= 15].copy()
    d["ano_trimestre"] = d["ano_trimestre"].astype(int)
    d["t"] = d["ano_encuesta"].astype(int) * 12 + d["mes_encuesta"].astype(int)
    return d.drop_duplicates(["idrph", "t"])


def _reenlace_por_desfase(B, D, max_lag=5):
    """Reenlace de la misma persona por desfase en meses, medido con los datos en mano.

    Los dos parquets cubren seis meses de entrevista CONTIGUOS —los tres del trimestre base
    y los tres del de llegada—, así que los desfases de 1 a 5 meses son todos medibles aquí
    mismo. Esto estaba antes como tabla transcrita en el JSON, y una cifra transcrita en la
    evidencia miente en silencio si el diseño cambia: el panel es un hecho del operativo del
    INE, no una constante. Ahora se recomputa en cada release.

    Lo que tiene que salir: CERO en los desfases que no son múltiplo de tres, porque el panel
    revisita cada tres meses. Si alguno deja de ser cero, cambió el operativo o el enlace está
    cruzando personas que no son la misma.
    """
    todo = pd.concat([B[["idrph", "t"]], D[["idrph", "t"]]], ignore_index=True).drop_duplicates()
    por_mes = todo.groupby("t")["idrph"].apply(set)
    meses = set(por_mes.index)
    out = {}
    for lag in range(1, max_lag + 1):
        base = enl = 0
        for t in sorted(meses):
            if t + lag not in meses:
                continue
            base += len(por_mes[t])
            enl += len(por_mes[t] & por_mes[t + lag])
        if base:
            out[str(lag)] = {"n_base": base, "n_reenlazados": enl,
                             "pct": _round(100 * enl / base, 2)}
    return out


def build_flujos_3m(base_micro, dest_micro, mes_central: int):
    B, D = _prep_panel(base_micro), _prep_panel(dest_micro)
    mc_base = int(((mes_central - 3 - 1) % 12) + 1)
    reenlace = _reenlace_por_desfase(B, D)
    pares, no_derivable = [], {}
    fuera_de_desfase = 0

    for y in sorted(int(x) for x in D["ano_trimestre"].unique()):
        d = D[D.ano_trimestre == y]
        # El trimestre base se define por los MESES de entrevista, tres antes de cada mes
        # del trimestre de llegada. Así el par queda bien incluso cuando el trimestre
        # cruza el año (DEF, NDE), donde `ano_trimestre` no alinea.
        meses_base = {int(t) - 3 for t in d["t"].unique()}
        b = B[B["t"].isin(meses_base)]
        if not len(b):
            continue
        par = b.merge(d, on="idrph", suffixes=("0", "1"))
        # El panel solo revisita cada tres meses, así que TODO enlace entre estos dos
        # trimestres tiene que estar a exactamente tres meses. Se comprueba en vez de
        # suponerse: lo que no cumple se descarta y se cuenta.
        desfase = par["t1"] - par["t0"]
        fuera_de_desfase += int((desfase != 3).sum())
        # El `drop_duplicates` es un seguro que no debería activarse nunca: dentro de un
        # trimestre una persona aparece una sola vez (meses separados por 1 o 2, y el panel
        # solo revisita en múltiplos de 3), así que el merge da como máximo una fila por
        # `idrph`. Lo que garantiza esa premisa es `reenlace_por_desfase`, que mide el cero
        # en los desfases 1, 2, 4 y 5; el validador lo exige en cada release.
        par = par[desfase == 3].drop_duplicates("idrph")

        def _ind(dd, suf="", peso=None):
            w = dd[peso] if peso else pd.Series(1.0, index=dd.index)
            pet = w.sum()
            o = w[dd["activ" + suf] == 1].sum()
            do = w[dd["activ" + suf] == 2].sum()
            ft = o + do
            return (_round(100 * o / pet, 2) if pet else None,
                    _round(100 * do / ft, 2) if ft else None)

        n_base, n_enl = len(b), len(par)
        to_f, td_f = _ind(b)
        etiqueta = (f"{MESES_CENTRALES[mc_base][0]} → {MESES_CENTRALES[mes_central][0]} {y}")
        enlace = {
            "n_muestra_base": n_base,
            "n_enlazados": n_enl,
            "pct_permanencia": _round(100 * n_enl / n_base, 1) if n_base else None,
            "intervalo": "exactamente 3 meses (comprobado enlace por enlace, no supuesto)",
        }
        if n_enl < MIN_ENLACES:
            no_derivable[etiqueta] = (
                f"No enlazable: {n_enl} personas de {n_base:,} en la muestra base. Sin "
                f"transiciones para este par.".replace(",", ".")
            )
            pares.append({"ano": y, "etiqueta": etiqueta,
                          "mes_central_base": mc_base, "mes_central_destino": mes_central,
                          "enlace": enlace, "sesgo_de_permanencia": None,
                          "transiciones": None})
            continue

        to_e, td_e = _ind(par, "0")
        pares.append({
            "ano": y,
            "etiqueta": etiqueta,
            "mes_central_base": mc_base,
            "mes_central_destino": mes_central,
            "enlace": enlace,
            "sesgo_de_permanencia": {
                "nota": ("Indicadores del TRIMESTRE BASE calculados sobre la submuestra que "
                         "permanece, contra la muestra completa del mismo trimestre. Es la "
                         "dirección del sesgo, no una corrección aplicable."),
                "to_muestra_completa": to_f, "to_enlazados": to_e,
                "sesgo_to_pp": _round(to_e - to_f, 2) if (to_e and to_f) else None,
                "td_muestra_completa": td_f, "td_enlazados": td_e,
                "sesgo_td_pp": _round(td_e - td_f, 2) if (td_e and td_f) else None,
            },
            "transiciones": {
                "nota": ("Proporciones por fila dentro de la submuestra enlazada. NO son "
                         "estimaciones poblacionales."),
                "sin_ponderar": _transiciones(par),
                "ponderado_por_factor_del_periodo_base": _transiciones(par, "fact_cal0"),
            },
            "entre_los_que_siguen_ocupados": _sigue_ocupado(par),
            "quienes_entran_al_empleo": _entran_al_empleo(par),
            "por_edad_del_periodo_base": _flujos_por_edad(b, par),
        })

    return {
        "mes_central_destino": mes_central,
        "mes_central_base": mc_base,
        "nota": ("Transiciones de la MISMA persona a TRES meses, enlazada por `idrph` en el "
                 "panel rotativo de la ENE: del trimestre móvil "
                 f"{MESES_CENTRALES[mc_base][1]} al {MESES_CENTRALES[mes_central][1]} del "
                 "mismo año. Es el desfase más corto que el panel permite. No es una "
                 "estimación poblacional: ver advertencias."),
        "metodo": ("El enlace se hace sobre (`idrph`, mes de entrevista), no sobre el "
                   "trimestre móvil: un trimestre contiene tres meses de entrevista y una "
                   "misma entrevista aparece en los tres trimestres que la contienen. El "
                   "trimestre base se define por los meses de entrevista tres antes de cada "
                   "mes del trimestre de llegada, y se comprueba enlace por enlace que el "
                   "desfase sea exactamente de tres meses."),
        "por_que_no_hay_flujo_mes_a_mes": (
            "El panel revisita a la misma persona cada tres meses, nunca al mes siguiente. "
            "Medido sobre las entrevistas de 2022 a 2026: el reenlace a un mes y a dos meses "
            "es de CERO sobre más de 1,5 millones de entrevistas base, y a tres meses de "
            "67,6 %. Por eso la variación de ocupados entre dos trimestres móviles vecinos no "
            "se puede abrir en entradas y salidas: no hay con qué, y no es una limitación de "
            "esta capa sino del diseño de la encuesta."
        ),
        "reenlace_por_desfase": {
            "nota": ("Reenlace de la misma persona de 15 años o más según el desfase en meses, "
                     "RECOMPUTADO en cada release sobre los seis meses de entrevista contiguos "
                     "que cubren los dos trimestres de este par. Los desfases que no son "
                     "múltiplo de tres tienen que dar CERO: el panel revisita cada tres meses. "
                     "Si alguno deja de serlo, cambió el operativo del INE o el enlace está "
                     "cruzando personas distintas."),
            "pct_por_desfase_en_meses": reenlace,
            "fuera_del_panel": ("El panel llega hasta seis entrevistas, o quince meses. Más "
                                "allá no hay reenlace, y esos desfases no son medibles con los "
                                "dos trimestres de este par."),
        },
        "advertencias": [
            "`fact_cal` es un ponderador TRANSVERSAL: representa a la población en un "
            "trimestre, no a la submuestra que permanece tres meses. Las matrices se publican "
            "sin ponderar y ponderadas, y ninguna de las dos es un nivel poblacional.",
            "La permanencia a tres meses ronda el 70 % —muy por encima del 26 % del par "
            "anual— pero tampoco es aleatoria: `sesgo_de_permanencia` mide su dirección en "
            "cada par. Menos sesgo no es ausencia de sesgo.",
            "El horizonte es de tres meses, no de uno. No responde qué pasó en el último mes "
            "publicado: responde qué pasó entre el trimestre de hace un trimestre y este.",
            "`quienes_entran_al_empleo` da la composición de los entrantes, no su número. El "
            "saldo neto de la submuestra enlazada no reemplaza a la variación agregada ni la "
            "contradice: la submuestra no es representativa.",
            "Las transiciones describen qué pasó con esas personas, no por qué.",
        ],
        "corte_por_edad": {
            "donde": "`pares[].por_edad_del_periodo_base`",
            "nota": ("La misma matriz abierta por tramo de edad del TRIMESTRE BASE: se sigue a "
                     "la misma persona, así que la cohorte no se redefine a mitad del "
                     "intervalo. Las filas de cada tramo suman 100 % hacia los tres destinos; "
                     "los tramos NO suman entre sí."),
            "ventaja_sobre_el_par_anual": ("La submuestra enlazada a tres meses es casi el "
                                           "triple de la anual, así que las celdas del corte "
                                           "por edad dejan de ser decenas de casos."),
            "minimo_de_casos": (f"`alcanza_el_minimo_de_casos_del_ine` es falso bajo "
                                f"{MIN_CASOS_INE} casos, el umbral del propio INE."),
        },
        "enlaces_descartados_por_desfase": fuera_de_desfase,
        "no_derivable": no_derivable,
        "pares": pares,
    }


# --------------------------------------------------------------------------
# 6-ter. TRAYECTORIAS — la misma persona en cinco puntos seguidos del panel
# --------------------------------------------------------------------------
# Los dos bloques anteriores miden PARES: un origen y un destino. Un par no distingue
# a quien estuvo ocupado todo el año de quien entró y salió tres veces y volvió a estar
# ocupado al final: los dos aparecen como «ocupado → ocupado». La trayectoria sí, porque
# usa las SEIS entrevistas del panel —aquí las cinco que caben en doce meses— como una
# secuencia y no como dos extremos.
#
# Lo que esto agrega y los pares no pueden dar:
#   · ESTABILIDAD. Qué parte del empleo es el mismo empleo todo el año y qué parte es
#     rotación. Un par lo esconde por construcción.
#   · EXPOSICIÓN contra FOTO. La tasa de desocupación mide un instante; la trayectoria
#     mide a cuánta gente le pasó en doce meses. Son cifras de distinto orden y la
#     diferencia entre las dos es un hecho, no un matiz.
#   · RETENCIÓN ASIMÉTRICA de la formalidad: la pregunta no es cuántos cambiaron, sino
#     desde dónde. Un par da el flujo neto entre formal e informal; la secuencia da la
#     probabilidad de salir de cada uno.
#
# ESTO NO ES UN HORIZONTE PAREADO NUEVO. El ADR-0005 postergó los pares de 6 y 9 meses
# por falta de una pregunta que los pidiera, y esa postergación sigue en pie: aquí los
# desfases de 6 y 9 meses aparecen como puntos INTERMEDIOS de una ventana de doce, no
# como matrices origen-destino propias. Quien necesite la matriz a seis meses no la
# encontrará acá.
#
# COBERTURA, y es la parte contraintuitiva: una persona puede haber sido entrevistada en
# los cinco puntos y NO tener trayectoria completa. El módulo de actividad de la ENE
# empieza a los 15 años, así que quien cumplió 15 durante la ventana no tiene estado en
# los puntos previos —fue entrevistado, pero estaba fuera del universo—. En el release
# 2026-09-aso son 254 personas de 15.699. No es pérdida de enlace: es el universo de la
# encuesta, y por eso va declarado en `enlace.nota_de_cobertura` en vez de quedar como
# una diferencia inexplicada entre dos conteos.

LAGS_TRAYECTORIA = (12, 9, 6, 3, 0)  # orden CRONOLÓGICO: p0 el más antiguo, p4 el release
ESTADO_LETRA = {1: "O", 2: "D", 3: "F"}
VARS_TRAYECTORIA = ("activ", "ocup_form", "ocup_form_def", "categoria_ocupacion")
TOP_SECUENCIAS = 12


def _dist_pct(serie, total, claves=None):
    """Distribución en % de una serie de conteos, con las claves como texto."""
    if not total:
        return None
    vc = serie.value_counts()
    claves = claves if claves is not None else sorted(vc.index)
    return {str(k): _round(100 * int(vc.get(k, 0)) / total, 2) for k in claves}


def _secuencias(tray):
    """La secuencia de estados de cada persona como texto: 'OOOOO', 'OFFFF', …"""
    cols = [f"activ_p{k}" for k in range(len(LAGS_TRAYECTORIA))]
    letras = [tray[c].map(ESTADO_LETRA) for c in cols]
    return letras[0].str.cat(letras[1:])


def _retencion_formalidad(sub):
    """Retención de la formalidad entre quienes están ocupados en TODOS los puntos.

    La formalidad no está definida fuera del empleo, así que esto solo se puede leer en
    quien no sale del empleo en la ventana. La cifra que importa no es cuántos cambian
    —son pocos— sino la ASIMETRÍA: la probabilidad de terminar formal viniendo de formal
    contra la de terminar formal viniendo de informal.
    """
    n = len(LAGS_TRAYECTORIA)
    cols = [f"ocup_form_p{k}" for k in range(n)]
    val = sub[sub[cols].isin([1, 2]).all(axis=1)]
    cols_def = [f"ocup_form_def_p{k}" for k in range(n)]
    if len(val) and all(c in val.columns for c in cols_def):
        # La retención solo se lee si los cinco puntos usan la misma definición.
        misma = val[val[cols_def].nunique(axis=1) == 1]
        if not len(misma):
            return {"no_derivable": NO_DERIVABLE_QUIEBRE_FORMALIDAD}
        val = misma
    if not len(val):
        # Un null sin explicación en la evidencia se lee como un hueco de la capa. La razón
        # casi siempre es la fuente: `ocup_form` no existe en los microdatos de la ENE antes
        # de 2017, así que las ventanas que terminan antes no tienen formalidad que seguir.
        falta = not sub[cols].notna().any().any()
        return {"no_derivable": (
            "`ocup_form` (formalidad) no está en los microdatos de la ENE en esta ventana: la "
            "variable aparece desde 2017. Sin ella en los cinco puntos no hay retención que "
            "medir." if falta else
            "Nadie de esta ventana declara formalidad en los cinco puntos.")}
    es_formal = val[cols] == 1
    todos_f = int(es_formal.all(axis=1).sum())
    todos_i = int((val[cols] == 2).all(axis=1).sum())
    tot = len(val)
    f0 = val[val[cols[0]] == 1]
    i0 = val[val[cols[0]] == 2]
    ult = cols[-1]
    return {
        "nota": ("Solo entre quienes están ocupados en los cinco puntos y declaran "
                 "formalidad en todos: fuera del empleo la variable no existe, así que "
                 "este bloque NO habla de quien entra o sale del empleo."),
        "n": tot,
        "formal_en_todos_los_puntos_pct": _round(100 * todos_f / tot, 2),
        "informal_en_todos_los_puntos_pct": _round(100 * todos_i / tot, 2),
        "cambio_de_formalidad_alguna_vez_pct": _round(100 * (tot - todos_f - todos_i) / tot, 2),
        "segun_el_primer_punto": {
            "nota": ("La asimetría es la lectura: las dos filas se comparan entre sí, no "
                     "con el total."),
            "desde_formal": ({"n": len(f0),
                              "termina_formal_pct": _round(100 * float((f0[ult] == 1).mean()), 2),
                              "termina_informal_pct": _round(100 * float((f0[ult] == 2).mean()), 2)}
                             if len(f0) else None),
            "desde_informal": ({"n": len(i0),
                                "termina_formal_pct": _round(100 * float((i0[ult] == 1).mean()), 2),
                                "termina_informal_pct": _round(100 * float((i0[ult] == 2).mean()), 2)}
                               if len(i0) else None),
        },
    }


def _persistencia_categoria(sub):
    """Cuántas categorías ocupacionales distintas tuvo en la ventana quien no sale del empleo."""
    n = len(LAGS_TRAYECTORIA)
    cols = [f"categoria_ocupacion_p{k}" for k in range(n)]
    val = sub[sub[cols].notna().all(axis=1)]
    if not len(val):
        return None
    # Los códigos 5 y 6 son el mismo grupo en el resto de la capa: se fusionan antes de
    # contar distintas, o un cambio de puertas afuera a puertas adentro contaría como
    # cambio de categoría cuando la capa publica una sola.
    fus = val[cols].replace({6: 5})
    distintas = fus.nunique(axis=1)
    return {
        "nota": ("Categorías CISE-93 distintas que ocupó la misma persona en la ventana, "
                 "entre quienes están ocupados en los cinco puntos y declaran categoría en "
                 "todos. Servicio doméstico puertas afuera y puertas adentro cuentan como "
                 "una sola categoría, igual que en el resto de la capa."),
        "n": len(val),
        "categorias_distintas_pct": _dist_pct(distintas, len(val)),
    }


def _historia_de_los_ocupados(tray, seqs):
    """De dónde vienen los ocupados del último punto, y quiénes acaban de entrar.

    `entran_en_el_ultimo_tramo` va SIEMPRE contra el perfil de quienes llevan la ventana
    completa ocupados, por la misma razón que en el bloque a tres meses (ADR-0005): una
    composición de entrantes aislada invita a la lectura que no se sostiene.
    """
    n_pt = len(LAGS_TRAYECTORIA)
    oc = tray[seqs.str[-1] == "O"]
    n = len(oc)
    if not n:
        return None
    s = seqs[oc.index]
    # Racha ocupada contada desde el último punto hacia atrás: 5 es la ventana completa.
    racha = pd.Series(0, index=oc.index, dtype=int)
    activa = pd.Series(True, index=oc.index)
    for k in range(n_pt - 1, -1, -1):
        activa &= oc[f"activ_p{k}"] == 1
        racha += activa.astype(int)
    ent = oc[s.str[-2] != "O"]
    siempre = oc[s == "O" * n_pt]
    return {
        "n": n,
        "estado_en_el_primer_punto_pct": {
            "ocupado": _round(100 * float((s.str[0] == "O").mean()), 2),
            "desocupado": _round(100 * float((s.str[0] == "D").mean()), 2),
            "fuera_de_la_fuerza_de_trabajo": _round(100 * float((s.str[0] == "F").mean()), 2),
        },
        "racha_ocupada_hacia_atras_pct": {
            "nota": ("Puntos consecutivos ocupado contando desde el último hacia atrás. "
                     f"`{n_pt}` es la ventana completa; `1` es quien no estaba ocupado tres "
                     "meses antes."),
            "por_puntos": _dist_pct(racha, n, claves=range(1, n_pt + 1)),
        },
        "entran_en_el_ultimo_tramo": ({
            "nota": ("No estaba ocupado en el punto anterior —tres meses antes— y lo está en "
                     "el del release. El perfil va junto al de quienes llevan la ventana "
                     "completa ocupados: una composición de entrantes solo significa algo "
                     "contra la del empleo que ya existía."),
            "n": len(ent),
            "pct_de_los_ocupados_del_ultimo_punto": _round(100 * len(ent) / n, 2),
            "origen_pct": {
                "desde_desocupado": _round(100 * float((s[ent.index].str[-2] == "D").mean()), 2),
                "desde_fuera_de_la_fuerza_de_trabajo":
                    _round(100 * float((s[ent.index].str[-2] == "F").mean()), 2),
            },
            "perfil_de_los_que_entran": {
                "sin_ponderar": _perfil_ocupados(ent, f"_p{n_pt - 1}"),
                "ponderado_por_factor_del_trimestre_de_llegada":
                    _perfil_ocupados(ent, f"_p{n_pt - 1}", "fact_cal"),
            },
            "perfil_de_los_ocupados_en_todos_los_puntos": {
                "sin_ponderar": _perfil_ocupados(siempre, f"_p{n_pt - 1}"),
                "ponderado_por_factor_del_trimestre_de_llegada":
                    _perfil_ocupados(siempre, f"_p{n_pt - 1}", "fact_cal"),
            },
        } if len(ent) else None),
    }


def _perfil_transversal(d, suf="", peso=None):
    """TO, TD, TP, informalidad y edad media de un conjunto, para medir el sesgo."""
    w = d[peso] if peso else pd.Series(1.0, index=d.index)
    tot = w.sum()
    if not tot:
        return None
    a = d["activ" + suf]
    o, do = w[a == 1].sum(), w[a == 2].sum()
    ft = o + do
    val = d[(a == 1) & d["ocup_form" + suf].isin([1, 2])]
    wv = val[peso] if peso else pd.Series(1.0, index=val.index)
    tv = wv.sum()
    return {
        "to": _round(100 * o / tot, 2),
        "td": _round(100 * do / ft, 2) if ft else None,
        "tp": _round(100 * ft / tot, 2),
        "informalidad": (_round(100 * wv[val["ocup_form" + suf] == 2].sum() / tv, 2)
                         if tv else None),
        "edad_promedio": _round(float((d["edad" + suf] * w).sum() / tot), 1),
    }


def _sesgo_de_la_submuestra(completa, tray):
    """Cuánto se aparta la submuestra con trayectoria completa de la muestra del trimestre.

    Sobrevivir cinco entrevistas no es aleatorio: selecciona hogares que no se mudan. El
    bloque mide la dirección y el tamaño del desvío, y comprueba de paso lo que NO se puede
    hacer con él: `fact_cal` está calibrado a la muestra completa del trimestre, así que
    aplicarlo a la submuestra no corrige el sesgo. Se publican las dos versiones para que
    eso se vea en la evidencia en vez de quedar como advertencia de prosa.
    """
    n_pt = len(LAGS_TRAYECTORIA) - 1
    a = _perfil_transversal(completa)
    b = _perfil_transversal(tray, f"_p{n_pt}")
    aw = _perfil_transversal(completa, peso="fact_cal")
    bw = _perfil_transversal(tray, f"_p{n_pt}", "fact_cal")
    if not (a and b and aw and bw):
        return None

    def brecha(x, y):
        return {k: (_round(y[k] - x[k], 2) if (x.get(k) is not None and y.get(k) is not None)
                    else None) for k in x}

    return {
        "nota": ("Indicadores del TRIMESTRE DEL RELEASE calculados sobre la submuestra con "
                 "trayectoria completa, contra la muestra completa del mismo trimestre. Es la "
                 "dirección y el tamaño del sesgo, no una corrección aplicable."),
        "sin_ponderar": {"muestra_completa": a, "trayectorias": b, "brecha_pp": brecha(a, b)},
        "ponderado_por_fact_cal": {"muestra_completa": aw, "trayectorias": bw,
                                   "brecha_pp": brecha(aw, bw)},
        "fact_cal_no_corrige": ("Comparar las dos brechas: `fact_cal` es un ponderador "
                                "TRANSVERSAL calibrado a la muestra completa del trimestre, no "
                                "a quien permanece doce meses. Aplicarlo a la submuestra no "
                                "cierra la brecha. Por eso las cifras de este bloque se leen "
                                "como ESTRUCTURA de transiciones y nunca como niveles: para "
                                "niveles está la evidencia transversal de la capa."),
        "unidad": "Brechas en puntos porcentuales, salvo `edad_promedio`, que va en años.",
    }


def _reenlace_por_ano(P, lags=(3, 6, 9, 12)):
    """Reenlace de la misma persona por desfase Y por año de la entrevista base.

    Se recomputa en cada release, por la razón del ADR-0005: el panel es un hecho del
    operativo del INE, no una constante. Y aquí hace falta por algo más: la permanencia a
    doce meses CAYÓ de ~35 % (2010-2017) a ~25 % (2021-2026), con el corte en 2018-2019. Sin
    esta tabla, la caída del porcentaje de trayectorias completas entre las ventanas viejas y
    las nuevas se lee como si hubiera cambiado el mercado laboral, cuando lo que cambió es
    cuánta gente retiene el panel.
    """
    por_mes = P.groupby("t")["idrph"].apply(set)
    meses = sorted(int(x) for x in por_mes.index)
    conj = {t: por_mes[t] for t in meses}
    disponible = set(meses)
    out = {}
    for t in meses:
        out.setdefault(str(t // 12), {})
    for lag in lags:
        acc = {}
        for t in meses:
            if (t + lag) not in disponible:
                continue
            a = acc.setdefault(t // 12, [0, 0])
            a[0] += len(conj[t])
            a[1] += len(conj[t] & conj[t + lag])
        for y, (b, e) in acc.items():
            if b:
                out[str(y)][f"{lag}m"] = _round(100 * e / b, 1)
    return {y: v for y, v in out.items() if v}


def build_trayectorias(panel_micro, mes_central: int):
    """Trayectorias de cinco puntos seguidos del panel, una ventana por año."""
    P = _prep_panel(panel_micro)
    n_pt = len(LAGS_TRAYECTORIA)
    idx = P.set_index(["idrph", "t"])[list(VARS_TRAYECTORIA) + ["edad"]].sort_index()
    meses_con_datos = set(P["t"].unique())
    reenlace_ano = _reenlace_por_ano(P)
    ventanas, no_derivable = [], {}

    # `int()` a propósito: `t` viene de numpy y un int64 en una clave del JSON hace
    # fallar la serialización al final de la corrida, no aquí.
    anos = sorted({int(t) // 12 for t in meses_con_datos})
    for y in anos:
        dest_t = {a * 12 + m for a, m in _meses_del_trimestre(y, mes_central)}
        d = P[P["t"].isin(dest_t)]
        if not len(d):
            continue
        etiqueta = (f"{MESES_CENTRALES[mes_central][0]} {y - 1} → "
                    f"{MESES_CENTRALES[mes_central][0]} {y}")
        # Si el punto más antiguo no tiene ni un mes de entrevista en los datos, la ventana
        # no existe: no es una pérdida de enlace, es que la serie no llega tan atrás.
        if not any((t - LAGS_TRAYECTORIA[0]) in meses_con_datos for t in dest_t):
            continue

        # Cada punto se busca por DESFASE EXACTO sobre (`idrph`, mes de entrevista): la
        # clave (persona, t − desfase). Así el intervalo entre puntos es de tres meses por
        # construcción y no hay nada que suponer ni que descartar después.
        tray = d[["idrph", "t", "fact_cal"]].copy()
        for k, lag in enumerate(LAGS_TRAYECTORIA):
            sub = idx.reindex(pd.MultiIndex.from_arrays([tray["idrph"], tray["t"] - lag]))
            for v in list(VARS_TRAYECTORIA) + ["edad"]:
                tray[f"{v}_p{k}"] = sub[v].to_numpy()

        cols_activ = [f"activ_p{k}" for k in range(n_pt)]
        completas = tray[tray[cols_activ].notna().all(axis=1)].copy()
        for c in cols_activ:
            completas[c] = completas[c].astype(int)
        n_dest, n_tray = len(d), len(completas)

        # Permanencia según cuántos puntos consecutivos se exijan hacia atrás: tiene que
        # decaer, y el valor de dos puntos es el mismo reenlace a tres meses que mide el
        # bloque anterior. Es el centinela del enlace: si no decae, algo está cruzando
        # personas distintas.
        por_exigidos, viva = {}, pd.Series(True, index=tray.index)
        for k in range(n_pt - 1, -1, -1):
            viva &= tray[f"activ_p{k}"].notna()
            exigidos = n_pt - k
            if exigidos >= 2:
                por_exigidos[str(exigidos)] = _round(100 * int(viva.sum()) / n_dest, 2)

        enlace = {
            "n_muestra_destino": n_dest,
            "n_trayectorias_completas": n_tray,
            "pct_del_destino": _round(100 * n_tray / n_dest, 2) if n_dest else None,
            "intervalo": ("cinco puntos separados por exactamente tres meses, buscados por "
                          "desfase sobre (`idrph`, mes de entrevista) y no supuestos"),
            "permanencia_por_puntos_exigidos_pct": por_exigidos,
            "nota_de_cobertura": ("Una persona puede haber sido entrevistada en los cinco "
                                  "puntos y no tener trayectoria completa: el módulo de "
                                  "actividad de la ENE empieza a los 15 años, así que quien "
                                  "cumplió 15 durante la ventana queda sin estado en los "
                                  "puntos previos. No es pérdida de enlace, es el universo "
                                  "de la encuesta."),
        }
        if n_tray < MIN_ENLACES:
            no_derivable[etiqueta] = (
                f"No enlazable: {n_tray} trayectorias completas de {n_dest:,} en la muestra "
                f"del trimestre. Sin secuencias para esta ventana.".replace(",", ".")
            )
            ventanas.append({"ano": y, "etiqueta": etiqueta, "enlace": enlace,
                             "sesgo_de_la_submuestra": None, "estabilidad": None,
                             "secuencias": None})
            continue

        seqs = _secuencias(completas)
        cambios = sum((seqs.str[k] != seqs.str[k + 1]).astype(int) for k in range(n_pt - 1))
        iguales = int((cambios == 0).sum())
        vc = seqs.value_counts()
        siempre_oc = completas[seqs == "O" * n_pt]
        paso_d = float(seqs.str.contains("D").mean())
        foto_d = float((seqs.str[-1] == "D").mean())

        ventanas.append({
            "ano": y,
            "etiqueta": etiqueta,
            "puntos": [{"p": k, "ano": (y * 12 + mes_central - 1 - lag) // 12,
                        "desfase_en_meses": lag,
                        "mes_central": ((y * 12 + mes_central - 1 - lag) % 12) + 1}
                       for k, lag in enumerate(LAGS_TRAYECTORIA)],
            "enlace": enlace,
            "sesgo_de_la_submuestra": _sesgo_de_la_submuestra(d, completas),
            "estabilidad": {
                "nota": ("Un par origen-destino no distingue a quien no se movió de quien "
                         "volvió al mismo estado: la secuencia sí."),
                "mismo_estado_en_todos_los_puntos_pct": _round(100 * iguales / n_tray, 2),
                "cambios_de_estado_pct": _dist_pct(cambios, n_tray, claves=range(n_pt)),
                "promedio_de_cambios": _round(float(cambios.mean()), 2),
            },
            "secuencias": {
                "nota": ("El primer carácter es el punto más antiguo y el último el trimestre "
                         "del release. Se publican las más frecuentes, no las "
                         f"{3 ** n_pt} posibles."),
                "distintas_observadas": int(seqs.nunique()),
                "posibles": 3 ** n_pt,
                "mas_frecuentes": [{"secuencia": s, "n": int(v),
                                    "pct": _round(100 * int(v) / n_tray, 2)}
                                   for s, v in vc.head(TOP_SECUENCIAS).items()],
            },
            "exposicion_contra_la_foto": {
                "nota": ("La tasa de desocupación mide un instante; la trayectoria mide a "
                         "cuánta gente le pasó en doce meses. La RAZÓN entre las dos es la "
                         "lectura: los dos niveles vienen de una submuestra sesgada y no son "
                         "estimaciones poblacionales."),
                "desocupado_en_el_ultimo_punto_pct": _round(100 * foto_d, 2),
                "paso_por_la_desocupacion_alguna_vez_pct": _round(100 * paso_d, 2),
                "razon_exposicion_sobre_foto": _round(paso_d / foto_d, 2) if foto_d else None,
                "desocupado_en_todos_los_puntos_pct":
                    _round(100 * float((seqs == "D" * n_pt).mean()), 2),
            },
            "retencion_de_formalidad": _retencion_formalidad(siempre_oc),
            "persistencia_de_categoria": _persistencia_categoria(siempre_oc),
            "historia_de_los_ocupados_del_ultimo_punto":
                _historia_de_los_ocupados(completas, seqs),
        })

    return {
        "mes_central_destino": mes_central,
        "puntos": n_pt,
        "desfases_en_meses": list(LAGS_TRAYECTORIA),
        "nota": ("La MISMA persona en cinco puntos seguidos del panel rotativo de la ENE, "
                 "separados por tres meses, cubriendo doce: del trimestre móvil "
                 f"{MESES_CENTRALES[mes_central][1]} de un año al del siguiente. Mide "
                 "secuencias, no pares: estabilidad, exposición acumulada y retención. No es "
                 "una estimación poblacional: ver advertencias."),
        "metodo": ("Cada punto se busca por desfase exacto sobre (`idrph`, mes de entrevista) "
                   "—la clave (persona, t − desfase)—, así que el intervalo entre puntos es "
                   "de tres meses por construcción. Se publican solo las trayectorias con "
                   "estado de actividad en los cinco puntos."),
        "glosario_de_estados": {
            "O": "ocupado",
            "D": "desocupado",
            "F": "fuera de la fuerza de trabajo",
            "orden": ("El primer carácter es el punto más antiguo —doce meses antes del "
                      "release— y el último es el trimestre del release."),
        },
        "que_no_agrega": ("No son horizontes pareados nuevos. Los desfases de 6 y 9 meses "
                          "aparecen aquí como puntos INTERMEDIOS de una ventana de doce, no "
                          "como matrices origen-destino propias: esas siguen postergadas "
                          "(ADR-0005). Quien necesite la matriz a seis meses no la encontrará "
                          "en este bloque."),
        "advertencias": [
            "`fact_cal` es un ponderador TRANSVERSAL y NO corrige el sesgo de esta "
            "submuestra: el bloque `sesgo_de_la_submuestra` publica las brechas con y sin "
            "ponderar justamente para que eso se vea. Ninguna cifra de aquí es un nivel "
            "poblacional; para niveles está la evidencia transversal de la capa.",
            "Sobrevivir cinco entrevistas selecciona hogares estables: la submuestra es más "
            "vieja y menos activa que la muestra del trimestre. Todo lo que sigue se lee como "
            "ESTRUCTURA de transiciones, no como magnitud.",
            "La exposición acumulada a la desocupación es mucho mayor que la tasa del "
            "trimestre, y esa diferencia no es un error de ninguna de las dos: miden cosas "
            "distintas. La razón entre ambas es lo citable; los dos niveles, no.",
            "`retencion_de_formalidad` y `persistencia_de_categoria` se calculan SOLO entre "
            "quienes están ocupados en los cinco puntos. No describen a quien entra o sale "
            "del empleo, que es justamente el grupo con más informalidad.",
            "Las secuencias describen qué pasó con esas personas, no por qué. Una secuencia "
            "OFFFF no dice si fue despido, estudio, cuidado o jubilación.",
        ],
        "comparabilidad_entre_ventanas": {
            "nota": ("Las ventanas NO son comparables en su tamaño. La permanencia del panel a "
                     "doce meses cayó de alrededor del 35 % en 2010-2017 a alrededor del 25 % "
                     "en 2021-2026, con el corte en 2018-2019. Por eso el porcentaje de "
                     "trayectorias completas baja de ~34 % a ~19 % entre las ventanas viejas y "
                     "las nuevas: cambió cuánta gente retiene el panel, no el mercado "
                     "laboral. Lo comparable entre ventanas es la ESTRUCTURA —estabilidad, "
                     "razón de exposición, retención—, no el tamaño de la submuestra."),
            "reenlace_por_desfase_y_ano_pct": reenlace_ano,
            "como_leerlo": ("Porcentaje de personas de 15 años o más entrevistadas en un mes de "
                            "ese año que vuelven a aparecer `n` meses después. Recomputado en "
                            "cada release sobre los cuatro trimestres móviles de la ventana, no "
                            "transcrito."),
            "ojo_con_2019": ("El año 2019 cae a cero a doce meses: el operativo presencial se "
                             "suspendió en 2020. Es la misma razón por la que la ventana que "
                             "cruza ese período va en `no_derivable`."),
        },
        "no_derivable": no_derivable,
        "ventanas": ventanas,
    }


# --------------------------------------------------------------------------
# 7. PRECISIÓN — error estándar bajo el diseño muestral
# --------------------------------------------------------------------------
# Hasta aquí la capa publicaba cifras sin decir cuánta de su variación es muestreo.
# La ENE es una muestra estratificada por conglomerados, así que la varianza NO es la
# de un muestreo aleatorio simple: ignorar el diseño subestima el error (aquí, por un
# factor de 2,3 en la TD nacional).
#
# MÉTODO: linealización de Taylor para la razón + estimador «ultimate cluster».
#   Para R = Y/X, el valor linealizado de cada persona es u = (y − R·x)/X̂, y la
#   varianza del total Σw·u se estima por estrato sobre sus conglomerados:
#       Var = Σ_h  n_h/(n_h−1) · Σ_j (t_hj − t̄_h)²
#   con t_hj la suma de w·u del conglomerado j. Grados de libertad = conglomerados
#   menos estratos. El intervalo usa el cuantil t, no el normal, como hace el INE.
#
# ⚠ DOMINIOS (región, sexo, tramo de edad): el dominio se aplica a las VARIABLES, no
# a la muestra. Fuera del dominio el valor linealizado es 0 y el conglomerado sigue
# aportando a su estrato. Subsetear la muestra por dominio subestima la varianza, y es
# el error clásico al estimar por región.
#
# ⚠ COBERTURA: `conglomerado` solo viene en los microdatos públicos desde NDE 2019.
# Sin él no hay varianza de diseño, así que los trimestres anteriores no tienen
# intervalo y se declara, en vez de rellenarlos con una fórmula que no corresponde.
_Z975 = statistics.NormalDist().inv_cdf(0.975)


def _t975(gl: int) -> float:
    """Cuantil t de Student al 97,5 % por expansión de Cornish-Fisher sobre el normal.

    Evita una dependencia nueva (scipy) por una función de cuatro líneas. Con gl ≥ 10
    el error es < 1e-4, y aquí los grados de libertad son centenares o miles.
    """
    if gl <= 0:
        return float("nan")
    z, v = _Z975, float(gl)
    return (z + (z ** 3 + z) / (4 * v) + (5 * z ** 5 + 16 * z ** 3 + 3 * z) / (96 * v ** 2)
            + (3 * z ** 7 + 19 * z ** 5 + 17 * z ** 3 - 15 * z) / (384 * v ** 3))


MIN_CASOS_INE = 60  # el INE no lee una celda bajo 60 casos muestrales


def _fiabilidad(cv_pct, n, gl):
    """Etiquetas de fiabilidad del INE, aplicadas tal cual las define el instituto."""
    if n is not None and n < MIN_CASOS_INE:
        return f"no fiable (menos de {MIN_CASOS_INE} casos muestrales)"
    if gl is not None and gl < 9:
        return "no fiable (menos de 9 grados de libertad)"
    if cv_pct is None:
        return None
    if cv_pct > 30:
        return "no fiable (CV sobre 30 %)"
    if cv_pct > 15:
        return "poco fiable (CV entre 15 % y 30 %)"
    return "fiable (CV bajo 15 %)"


def _razon_con_error(sub, num, den, dominio=None):
    """Razón ponderada con su error estándar bajo el diseño. None si falta el diseño."""
    if "conglomerado" not in sub.columns or sub["conglomerado"].isna().all():
        return None
    w = sub["fact_cal"].to_numpy(dtype=float)
    y = np.asarray(num, dtype=float).copy()
    x = np.asarray(den, dtype=float).copy()
    if dominio is not None:
        m = np.asarray(dominio, dtype=bool)
        y, x = y * m, x * m
    tot_x = float((w * x).sum())
    if tot_x <= 0:
        return None
    R = float((w * y).sum()) / tot_x
    t = w * ((y - R * x) / tot_x)
    marco = pd.DataFrame({"h": sub["estrato"].to_numpy(), "c": sub["conglomerado"].to_numpy(),
                          "t": t})
    por_cong = marco.groupby(["h", "c"], sort=False)["t"].sum()
    var, n_cong, n_estr = 0.0, 0, 0
    for _, s in por_cong.groupby(level=0):
        n_h = len(s)
        n_cong += n_h
        n_estr += 1
        if n_h < 2:        # estrato con un solo conglomerado: no aporta varianza
            continue
        var += n_h / (n_h - 1) * float(((s - s.mean()) ** 2).sum())
    gl = n_cong - n_estr
    se = math.sqrt(var)
    n_dom = int((x > 0).sum())
    deff = None
    if 0 < R < 1 and n_dom:
        se_mas = math.sqrt(R * (1 - R) / n_dom)
        deff = _round((se / se_mas) ** 2, 2) if se_mas else None
    tc = _t975(gl)
    cv = 100 * se / R if R else None
    return {
        "valor_pct": _round(100 * R, 2),
        "se_pp": _round(100 * se, 3),
        "ic95_pp": [_round(100 * (R - tc * se), 2), _round(100 * (R + tc * se), 2)],
        "margen_pp": _round(100 * tc * se, 2),
        "cv_pct": _round(cv, 2),
        "deff": deff,
        "gl": gl,
        "n_muestral": n_dom,
        "fiabilidad": _fiabilidad(cv, n_dom, gl),
    }


def build_precision(micro, mes_central: int, ano: int):
    m = micro[micro["edad"] >= 15]
    disponible = sorted(int(a) for a in m.loc[m["conglomerado"].notna(), "ano_trimestre"].unique())
    if ano not in disponible:
        return {"mes_central": mes_central, "disponible": False,
                "nota": "El release no trae la variable de conglomerado: sin varianza de diseño."}

    act = m[m["ano_trimestre"] == ano]
    prev = m[m["ano_trimestre"] == ano - 1] if (ano - 1) in disponible else None

    def tasas(sub, dominio=None):
        o = (sub["activ"] == 1).to_numpy(dtype=float)
        do = (sub["activ"] == 2).to_numpy(dtype=float)
        ft = o + do
        uno = np.ones(len(sub), dtype=float)
        return {"td": _razon_con_error(sub, do, ft, dominio),
                "tp": _razon_con_error(sub, ft, uno, dominio),
                "to": _razon_con_error(sub, o, uno, dominio)}

    def con_delta(r_act, r_prev):
        """Variación con intervalo CONSERVADOR: ignora la covarianza del panel rotativo.

        Las muestras de dos años consecutivos se solapan (~26 % de las personas), y ese
        solape genera covarianza POSITIVA entre las dos estimaciones, que reduce la
        varianza de la diferencia. Ignorarla ensancha el intervalo: lo que se declara
        distinguible lo es, y algo distinguible puede quedar fuera. Se prefiere ese
        error al contrario.
        """
        if not r_act or not r_prev:
            return None
        d = r_act["valor_pct"] - r_prev["valor_pct"]
        se = math.sqrt(r_act["se_pp"] ** 2 + r_prev["se_pp"] ** 2)
        gl = min(r_act["gl"], r_prev["gl"])
        margen = _t975(gl) * se
        return {"delta_pp": _round(d, 2), "se_pp": _round(se, 3),
                "margen_pp": _round(margen, 2),
                "ic95_pp": [_round(d - margen, 2), _round(d + margen, 2)],
                "distinto_de_cero": bool(abs(d) > margen),
                "nota": "Intervalo conservador: ignora la covarianza del panel rotativo."}

    nac_act, nac_prev = tasas(act), (tasas(prev) if prev is not None else {})
    nacional = {k: {**v, "variacion": con_delta(v, nac_prev.get(k))} if v else None
                for k, v in nac_act.items()}

    claves = {
        "sexo": lambda d: d["sexo"].map(SEXO),
        "edad": lambda d: _bin_edad(d),
        "region": lambda d: d["region"].map(REGION),
        "nacionalidad": lambda d: d["nacionalidad"].apply(
            lambda x: "Chileno/a" if x == 152 else ("Extranjero/a" if pd.notna(x) else None)),
    }
    # Los tres indicadores por grupo, no solo la TD. «La participación femenina marcó un
    # récord» es una variación de TP DENTRO de un grupo, y sin su error no hay forma de
    # decir si supera el muestreo: en la auditoría del 27-11-2026 hubo que declararla no
    # derivable siendo una cifra de portada.
    #
    # ⚠ EL DENOMINADOR es el error fácil de cometer aquí, y por eso se reusa `tasas()` en
    # vez de repetir las razones: la TD se calcula sobre la FUERZA DE TRABAJO del grupo y
    # la TP y la TO sobre su POBLACIÓN EN EDAD DE TRABAJAR. Usar el mismo denominador para
    # las tres da cifras plausibles con errores equivocados.
    cortes = {}
    for dim, fn in claves.items():
        g_act, g_prev = fn(act), (fn(prev) if prev is not None else None)
        grupos = []
        for clave in sorted(x for x in g_act.dropna().unique()):
            r = tasas(act, (g_act == clave).to_numpy())
            rp = {}
            if prev is not None and (g_prev == clave).any():
                rp = tasas(prev, (g_prev == clave).to_numpy())
            if not r.get("td"):
                continue
            g = {"clave": clave}
            for ind in ("td", "tp", "to"):
                g[ind] = r.get(ind)
                g[f"variacion_{ind}"] = con_delta(r.get(ind), rp.get(ind))
            grupos.append(g)
        grupos.sort(key=lambda x: -x["td"]["valor_pct"])
        cortes[dim] = grupos

    return {
        "mes_central": mes_central,
        "disponible": True,
        "ano": ano,
        "nota": ("Error estándar e intervalo de confianza al 95 % bajo el diseño muestral real "
                 "de la ENE (estratos y conglomerados), no bajo muestreo aleatorio simple. "
                 "Dice cuánta de la diferencia entre dos cifras puede ser muestreo."),
        "metodo": ("Linealización de Taylor para la razón más estimador de ultimate cluster: "
                   "Var = Σ_h n_h/(n_h−1) · Σ_j (t_hj − t̄_h)², con t_hj la suma de los valores "
                   "linealizados ponderados de cada conglomerado. Grados de libertad = "
                   "conglomerados − estratos. El intervalo usa el cuantil t, como el INE."),
        "indicadores_por_grupo": {
            "cuales": ["td", "variacion_td", "tp", "variacion_tp", "to", "variacion_to"],
            "denominadores": ("La TD de un grupo se calcula sobre la FUERZA DE TRABAJO del "
                              "grupo; la TP y la TO, sobre su POBLACIÓN EN EDAD DE TRABAJAR. "
                              "Por eso el `n_muestral` de la TP y la TO es mayor que el de la "
                              "TD en el mismo grupo, y sus errores no son comparables entre sí."),
            "por_que": ("Las afirmaciones públicas sobre participación y ocupación se hacen "
                        "dentro de un grupo («la participación femenina marcó un récord»), no "
                        "solo a nivel nacional. Sin el error de esa variación la capa no puede "
                        "decir si la cifra supera su propio muestreo."),
        },
        "cobertura": {
            "anos_con_diseno": disponible,
            "nota": ("La variable de conglomerado solo viene en los microdatos públicos desde "
                     "NDE 2019. Los trimestres anteriores no tienen intervalo: no se rellenan "
                     "con una fórmula de muestreo aleatorio simple, que subestimaría el error."),
        },
        "fiabilidad_segun_ine": {
            "fiable": "CV bajo 15 %",
            "poco_fiable": "CV entre 15 % y 30 %",
            "no_fiable": "CV sobre 30 %, menos de 60 casos muestrales o menos de 9 grados de libertad",
        },
        "advertencias": [
            "El intervalo cubre el error de MUESTREO, no el de medición: no dice nada sobre "
            "respuestas mal declaradas, no respuesta ni errores de clasificación.",
            "Dos intervalos que se solapan no prueban que las cifras sean iguales; dos que no "
            "se solapan sí indican que la diferencia excede el muestreo. Para comparar dos "
            "grupos, el intervalo que corresponde es el de su DIFERENCIA, no el de cada uno.",
            "El intervalo de una variación ignora la covarianza del panel rotativo y por eso es "
            "conservador: ensancha el intervalo en vez de estrecharlo.",
        ],
        "nacional": nacional,
        "cortes": cortes,
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    generado = datetime.date.today().isoformat()

    maestra = pd.read_parquet(MAESTRA)
    serie_nac = build_nacional(maestra, definiciones_formalidad())
    ult = serie_nac[-1]
    mc = ult["mes_central"]
    release = f"{ult['ano']}-{mc:02d}-{MESES_CENTRALES[mc][0].lower()}"

    micro_path = MICRO_DIR / f"{MESES_CENTRALES[mc][2]}.parquet"
    micro = _leer_micro(
        micro_path,
        ["ano_trimestre", "ano_encuesta", "mes_encuesta", "edad", "sexo", "region",
                 "nacionalidad", "activ", "fact_cal", "idrph", "categoria_ocupacion",
                 "ocup_form", "ocup_form_def", "estrato", "conglomerado", "b14_rev4cl_caenes"],
    )
    cortes, anos_cortes = build_cortes(micro)

    snapshot = build_snapshot(serie_nac, cortes, release, generado,
                              casos_rama=_casos_por_rama(micro))
    tendencias = build_tendencias(serie_nac)
    tendencias_cortes = build_tendencias_cortes(cortes)
    descomposicion = build_descomposicion(cortes, serie_nac, mc)
    flujos = build_flujos(micro, mc)

    # El flujo a tres meses enlaza DOS trimestres móviles distintos, así que necesita el
    # parquet del trimestre base además del del release: tres meses antes del mes central,
    # dando la vuelta al año cuando hace falta (mes central 1 → 10 del año anterior).
    mc_base = ((mc - 3 - 1) % 12) + 1
    base_path = MICRO_DIR / f"{MESES_CENTRALES[mc_base][2]}.parquet"
    base_micro = _leer_micro(
        base_path,
        ["ano_trimestre", "ano_encuesta", "mes_encuesta", "edad", "activ", "fact_cal",
                 "idrph", "categoria_ocupacion", "ocup_form", "ocup_form_def", "estrato", "conglomerado"],
    )
    flujos_3m = build_flujos_3m(base_micro, micro, mc)

    # Las trayectorias de cinco puntos necesitan CUATRO trimestres móviles: el del release
    # y los centrados tres, seis y nueve meses antes. El punto de hace doce meses cae en el
    # mismo trimestre que el release pero del año anterior, así que no agrega un archivo.
    # Esos cuatro trimestres cubren los doce meses de entrevista sin solaparse —están
    # separados por tres meses—, así que cada entrevista entra una sola vez.
    COLS_PANEL = ["ano_trimestre", "ano_encuesta", "mes_encuesta", "edad", "activ", "fact_cal",
                  "idrph", "categoria_ocupacion", "ocup_form", "ocup_form_def"]
    extra = [_leer_micro(MICRO_DIR / f"{MESES_CENTRALES[((mc - k - 1) % 12) + 1][2]}.parquet",
                         COLS_PANEL)
             for k in (6, 9)]
    panel_micro = pd.concat([micro[COLS_PANEL], base_micro[COLS_PANEL], *extra],
                            ignore_index=True)
    del extra
    trayectorias = build_trayectorias(panel_micro, mc)
    del panel_micro

    precision = build_precision(micro, mc, int(ult['ano']))

    meta = {
        "release": release,
        "generado": generado,
        "generador": "scripts/generar_conocimiento.py",
        "fuentes": {
            "nacional": str(MAESTRA.relative_to(ROOT)),
            "cortes": str(micro_path.relative_to(ROOT)),
        },
        "cobertura_nacional": {
            "desde": f"{serie_nac[0]['ano']}-{serie_nac[0]['mes_central']:02d}",
            "hasta": f"{ult['ano']}-{mc:02d}",
            "periodos": len(serie_nac),
        },
        "cortes_mes_central": mc,
        "cortes_anos": [int(a) for a in anos_cortes],
    }

    def write(nombre, obj):
        (OUT / nombre).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  ✓ conocimiento/evidencia/{nombre}")

    print(f"Generando capa de conocimiento — release {release} (generado {generado})")
    write("_meta.json", meta)
    write("snapshot.json", snapshot)
    write("series-nacional.json", {"release": release, "serie": serie_nac})
    write("series-cortes.json", {"release": release, "mes_central": mc, "cortes": cortes})
    write("tendencias.json", {"release": release, **tendencias})
    write("tendencias-cortes.json", {
        "release": release,
        "mes_central": mc,
        "nota": f"Descriptores de tendencia por grupo de cada corte, sobre la serie anual "
                f"comparable del mes central {mc} ({MESES_CENTRALES[mc][0]}), año contra año. "
                f"Fuente: series-cortes.json. Tasas (td/tp/to) en 0-100; cambio_largo_plazo en "
                f"pp para tasas, absoluto + % para stocks.",
        "cortes": tendencias_cortes,
    })
    write("descomposicion.json", {"release": release, **descomposicion})
    write("flujos.json", {"release": release, **flujos, "tres_meses": flujos_3m,
                         "trayectorias": trayectorias})
    write("precision.json", {"release": release, **precision})
    print("Listo.")


if __name__ == "__main__":
    main()
