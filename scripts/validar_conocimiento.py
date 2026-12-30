"""Valida la Base de Conocimiento (`conocimiento/`) en tres vías independientes.

Correr DESPUÉS de `generar_conocimiento.py`, en cada release:

    python -m scripts.validar_conocimiento

Bloques de validación:
  A. Coherencia interna  — las sumas y las identidades de la propia base cuadran.
  B. vs microdatos       — recómputo independiente desde los microdatos (fact_cal).
  C. vs boletines INE    — contraste contra las cifras publicadas por el INE,
                           transcritas a mano en `conocimiento/referencia-ine.json`.

(B) detecta errores del generador; (C) detecta que la base entera se haya desviado
de la fuente oficial. Son complementarios: (B) puede pasar y (C) fallar.

⚠ (C) solo aplica a releases recientes. Los boletines anteriores a la recalibración
con proyecciones post-Censo 2017 NO coinciden con esta base (es esperado, no un error):
ver el caveat `recalibracion-censo-2017` en `conocimiento/metodologia.md`.

Sale con código 1 si alguna verificación falla (usable en CI).
"""
from __future__ import annotations

import json
import math
import pathlib
import sys

import numpy as np
import pandas as pd

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONO = ROOT / "conocimiento"
EVID = CONO / "evidencia"
MICRO_DIR = ROOT / "data" / "processed" / "microdatos"
INTEGRADO = ROOT / "data" / "processed" / "agregados" / "integrado" / "ene_trimestre_totales.parquet"

MESES = {1: "def", 2: "efm", 3: "fma", 4: "mam", 5: "amj", 6: "mjj",
         7: "jja", 8: "jas", 9: "aso", 10: "son", 11: "ond", 12: "nde"}
REGION = {1: "Tarapacá", 2: "Antofagasta", 3: "Atacama", 4: "Coquimbo", 5: "Valparaíso",
          6: "O'Higgins", 7: "Maule", 8: "Biobío", 9: "La Araucanía", 10: "Los Lagos",
          11: "Aysén", 12: "Magallanes", 13: "Metropolitana", 14: "Los Ríos",
          15: "Arica y Parinacota", 16: "Ñuble"}
GRUPOS_EDAD = [(15, 24, "15-24"), (25, 34, "25-34"), (35, 44, "35-44"),
               (45, 54, "45-54"), (55, 64, "55-64"), (65, 200, "65 y más")]
CATEGORIA = {1: "empleador", 2: "cuenta_propia", 3: "asalariado_sector_privado",
             4: "asalariado_sector_publico", 5: "servicio_domestico",
             6: "servicio_domestico", 7: "familiar_no_remunerado"}

TOL_PERSONAS = 5.0   # tolerancia por redondeo de la evidencia (ponderación fact_cal)
TOL_TASA = 0.06      # el boletín publica 1 decimal; la base, 2
TOL_PLANILLA = 20.0  # las planillas del INE vienen redondeadas: más holgura que TOL_PERSONAS

fallos: list[str] = []
checks = 0


def _recorta(xs: list, n: int = 3) -> str:
    """Una lista de 188 trimestres no se lee: se muestran los primeros y el total."""
    if not xs:
        return "ninguno"
    if len(xs) <= n:
        return str(xs)
    return f"{xs[:n]} y {len(xs) - n} más ({len(xs)} en total)"


def check(ok: bool, etiqueta: str, detalle: str = "") -> None:
    global checks
    checks += 1
    print(f"  {'✓' if ok else '✗'} {etiqueta}{('  — ' + detalle) if detalle else ''}")
    if not ok:
        fallos.append(etiqueta)


def main() -> int:
    snap = json.load(open(EVID / "snapshot.json", encoding="utf-8"))
    release = snap["release"]
    ano, mes = snap["periodo"]["ano"], snap["periodo"]["mes_central"]
    nac = snap["nacional"]
    print(f"Validando Base de Conocimiento — release {release}\n")

    # ---------------------------------------------------------------- A
    print("A. Coherencia interna de la base")
    check(abs(nac["ft"] - (nac["o"] + nac["do"])) <= TOL_PERSONAS,
          "identidad FT = O + DO", f"{nac['ft'] - nac['o'] - nac['do']:+.0f}")
    check(abs(100 * nac["do"] / nac["ft"] - nac["td"]) < 0.01, "TD = 100·DO/FT")
    check(abs(100 * nac["ft"] / nac["pet"] - nac["tp"]) < 0.01, "TP = 100·FT/PET")

    comp = {k: v for k, v in snap["composicion_ocupados"].items() if k != "_agregados"}
    suma_comp = sum(v["o"] for v in comp.values())
    check(abs(suma_comp - nac["o"]) <= TOL_PERSONAS,
          "composición por categoría suma ocupados", f"{suma_comp - nac['o']:+.0f}")

    f = snap["formalidad"]
    suma_f = f["o_formal"]["o"] + f["o_informal"]["o"]
    check(abs(suma_f - nac["o"]) <= TOL_PERSONAS,
          "formal + informal = ocupados", f"{suma_f - nac['o']:+.0f}")

    for dim, obj in snap["cortes"].items():
        s = sum(g["o"] for g in obj["grupos"])
        check(abs(s - nac["o"]) <= TOL_PERSONAS, f"corte '{dim}' suma ocupados",
              f"{s - nac['o']:+.0f}")

    des = snap.get("composicion_desocupados")
    if des:
        cob = des["_cobertura"]
        check(abs(cob["suma_grupos"] - nac["do"]) <= TOL_PERSONAS,
              "cesantes + buscan por primera vez = desocupados",
              f"{cob['suma_grupos'] - nac['do']:+.0f}")

    ram = snap.get("rama_actividad")
    if ram:
        cobr = ram["_cobertura"]
        suma_r = sum(v["o"] for v in ram["ramas"].values())
        check(abs(suma_r - cobr["suma_ramas"]) <= TOL_PERSONAS,
              "las ramas publicadas suman el total del bloque",
              f"{suma_r - cobr['suma_ramas']:+.0f}")
        check(abs(cobr["suma_ramas"] + cobr["sin_rama_declarada"] - nac["o"]) <= TOL_PERSONAS,
              "ramas + sin rama declarada = ocupados",
              f"sin rama: {cobr['sin_rama_declarada']:,.0f}")

    # Vínculo contractual: las dos particiones tienen que caber dentro de los dependientes,
    # y el denominador de cada proporción tiene que ser el que dice ser. El error que este
    # chequeo previene es calcular el «% indefinido» sobre los que tienen contrato escrito
    # en vez de sobre todos los dependientes: b9 pregunta por «contrato O ACUERDO», así que
    # su universo son todos. Con el denominador equivocado la cifra sube ~2 pp y sigue
    # pareciendo razonable.
    vc = snap.get("vinculo_contractual")
    if vc:
        dep = vc["denominador"]["dependientes"]
        cob = vc["_cobertura"]
        check(abs(cob["responden_contrato_escrito"] + cob["sin_dato_contrato_escrito"] - dep)
              <= TOL_PERSONAS, "contrato escrito + sin dato = dependientes",
              f"sin dato: {cob['sin_dato_contrato_escrito']:,.0f}")
        check(abs(cob["responden_duracion"] + cob["sin_dato_duracion"] - dep) <= TOL_PERSONAS,
              "indefinido + definido + sin dato = dependientes",
              f"sin dato: {cob['sin_dato_duracion']:,.0f}")
        peor = 0.0
        for bloque in ("contrato_escrito", "duracion"):
            for k, e in vc[bloque].items():
                if e.get("personas") and e.get("pct_dependientes") is not None:
                    peor = max(peor, abs(100 * e["personas"] / dep - e["pct_dependientes"]))
        check(peor < 0.01, "las proporciones de vínculo van sobre los dependientes",
              f"peor desvío {peor:.4f} pp")
        # b10 se pregunta solo a quien declara plazo definido y trae sus propios códigos de
        # no sabe / no responde, así que la partición cierra CON residuo, no sin él.
        tipos = sum(v["o"] for v in vc["plazo_definido_por_tipo"].values() if v.get("o"))
        check(abs(cob["suma_tipos_de_plazo"] + cob["sin_dato_tipo_de_plazo"]
                  - cob["plazo_definido"]) <= TOL_PERSONAS,
              "tipos de plazo definido + sin dato = plazo definido",
              f"sin dato: {cob['sin_dato_tipo_de_plazo']:,.0f}")
        check(abs(tipos - cob["suma_tipos_de_plazo"]) <= TOL_PERSONAS,
              "los tipos publicados suman el total del bloque", f"{tipos - cob['suma_tipos_de_plazo']:+.0f}")
        via = sum(v["o"] for v in vc["via_de_contratacion"].values() if v.get("o"))
        check(via <= dep + TOL_PERSONAS, "las vías de contratación caben en los dependientes",
              f"vías {via:,.0f} de {dep:,.0f}")

    # Descomposición composición / intra-grupo: la identidad tiene que cerrar SIN residuo, y
    # los aportes por grupo tienen que sumar cada efecto. El aporte de composición va centrado
    # en la tasa nacional, así que la suma de los centrados debe dar el mismo total que el
    # efecto agregado: si alguien quita el centrado, el total no cambia pero esta suma sí.
    desc_path = EVID / "descomposicion.json"
    if desc_path.exists():
        desc = json.load(open(desc_path, encoding="utf-8"))
        peor_res, peor_grp, n_casos = 0.0, 0.0, 0
        for hz in desc["horizontes"]:
            for tasa, obj in hz["tasas"].items():
                for dim, d in obj["dimensiones"].items():
                    n_casos += 1
                    peor_res = max(peor_res, abs(d["residuo_pp"]), abs(
                        d["delta_pp"] - (d["efecto_composicion_pp"] + d["efecto_intra_pp"])))
                    sc = sum(g["aporte_composicion_pp"] for g in d["grupos"])
                    si = sum(g["aporte_intra_pp"] for g in d["grupos"])
                    peor_grp = max(peor_grp, abs(sc - d["efecto_composicion_pp"]),
                                   abs(si - d["efecto_intra_pp"]))
        check(peor_res < 0.01, "descomposición: composición + intra = Δ de la tasa",
              f"{n_casos} casos, peor residuo {peor_res:.4f} pp")
        check(peor_grp < 0.01, "descomposición: los aportes por grupo suman cada efecto",
              f"peor desvío {peor_grp:.4f} pp")
        # El extremo final de cada descomposición es la tasa del release: si no coincide, la
        # descomposición se calculó sobre otros años o sobre otro mes central.
        ult = max(h["hasta"] for h in desc["horizontes"])
        peor_t = 0.0
        for hz in desc["horizontes"]:
            if hz["hasta"] != ult:
                continue
            for tasa, obj in hz["tasas"].items():
                for d in obj["dimensiones"].values():
                    peor_t = max(peor_t, abs(d["tasa_hasta"] - nac[tasa]))
        check(peor_t < 0.02, "descomposición: la tasa final es la del release",
              f"peor desvío {peor_t:.4f} pp")

    edu = snap.get("educacion")
    if edu:
        cob = edu["_cobertura"]
        check(abs(cob["suma_niveles"] + cob["sin_dato_de_nivel"] - nac["o"]) <= TOL_PERSONAS,
              "niveles educacionales + sin dato = ocupados",
              f"sin dato: {cob['sin_dato_de_nivel']:,.0f}")
        sup_tipos = sum(v["o"] for v in edu["superior_por_tipo"].values())
        check(abs(sup_tipos - edu["por_nivel"]["superior_completa"]["o"]) <= TOL_PERSONAS,
              "CFT + IP + universitaria = superior completa",
              f"{sup_tipos - edu['por_nivel']['superior_completa']['o']:+.0f}")
        d = edu["desajuste"]
        suma_d = (d["sup_en_puesto_alta_calificacion"]["o"]
                  + d["sup_en_puesto_no_alta_calificacion"]["o"])
        check(abs(suma_d - edu["por_nivel"]["superior_completa"]["o"]) <= TOL_PERSONAS,
              "desajuste (alta + no alta) = superior completa",
              f"{suma_d - edu['por_nivel']['superior_completa']['o']:+.0f}")
        t = 100 * d["sup_en_puesto_no_alta_calificacion"]["o"] / suma_d
        check(abs(t - edu["tasa_desajuste"]["valor"]) < 0.01, "tasa de desajuste bien calculada")

    sub = snap.get("subutilizacion")
    if sub:
        c = {k: v["o"] for k, v in sub["componentes"].items()}
        do_, idp = c["desocupados"], c.get("iniciadores_disponibles", 0)
        tpi_, ftp_ = c.get("parcial_involuntario", 0), c.get("fuerza_trabajo_potencial", 0)
        obe_, ft_, fta_ = c.get("ocupados_que_buscaron_empleo", 0), c["fuerza_trabajo"], c.get("fuerza_trabajo_ampliada")
        # Se recomputan desde los componentes: un renombre silencioso en la fuente puede
        # dejar una tasa publicada plausible pero fabricada (ver ADR-0002).
        esperado = {
            "su1": 100 * (do_ + idp) / (ft_ + idp),
            "su2": 100 * (do_ + idp + tpi_) / (ft_ + idp),
            "su3": 100 * (do_ + idp + ftp_) / fta_ if fta_ else None,
            "su4": 100 * (do_ + idp + tpi_ + ftp_) / fta_ if fta_ else None,
            "tpl": 100 * (do_ + idp + obe_) / (ft_ + idp),
        }
        for k, exp in esperado.items():
            got = sub["tasas"].get(k, {}).get("valor")
            if exp is None or got is None:
                continue
            check(abs(exp - got) < 0.02, f"{k} reproducible desde sus componentes",
                  f"calculado={exp:.3f} publicado={got}")
        if fta_:
            check(abs((ft_ + idp + ftp_) - fta_) <= TOL_PERSONAS,
                  "FTA = FT + ID + FTP", f"{ft_ + idp + ftp_ - fta_:+.0f}")
        t = {k: v["valor"] for k, v in sub["tasas"].items()}
        check(t["su1"] <= t["su2"] <= t["su4"] and t["su1"] <= t["su3"] <= t["su4"],
              "orden SU1 ≤ SU2/SU3 ≤ SU4")
        check(t["su1"] >= nac["td"], "SU1 ≥ TD (incorpora iniciadores disponibles)",
              f"su1={t['su1']} td={nac['td']}")
        check(idp > 0, "iniciadores disponibles > 0 (detecta el bug id/idisp de ADR-0002)",
              f"ID = {idp:,.0f}")

    ocu = snap.get("ocupacion_ciuo08")
    if ocu:
        s_g = sum(v["o"] for v in ocu["grupos"].values())
        check(abs(s_g - nac["o"]) <= TOL_PERSONAS, "grupos CIUO-08 suman ocupados",
              f"{s_g - nac['o']:+.0f}")
        alta = ocu["_agregados"]["alta_calificacion_g1_g3"]["o"]
        g13 = sum(ocu["grupos"][k]["o"] for k in
                  ("g1_directivos_gerentes", "g2_profesionales_cientificos",
                   "g3_tecnicos_nivel_medio"))
        check(abs(alta - g13) <= TOL_PERSONAS, "agregado alta calificación = G1+G2+G3")
        # El agregado CIUO-08 debe reproducir la columna que usa el desajuste educativo.
        if snap.get("educacion"):
            pat = snap["educacion"]["desajuste"]["puestos_alta_calificacion_total"]["o"]
            check(abs(alta - pat) <= TOL_PERSONAS,
                  "G1+G2+G3 coincide con `grupo_ciuo_alta` del desajuste educativo",
                  f"{alta - pat:+.0f}")

    jor = snap.get("jornada")
    if jor:
        cob = jor["_cobertura"]
        suma_tr = sum(v["o"] for v in jor["tramos"].values())
        check(abs(suma_tr - cob["o_declaran_horas"]) <= TOL_PERSONAS,
              "tramos de jornada suman los que declaran horas",
              f"{suma_tr - cob['o_declaran_horas']:+.0f}")
        check(abs(cob["o_declaran_horas"] + cob["no_declaran_horas"] - nac["o"]) <= TOL_PERSONAS,
              "declaran + no declaran horas = ocupados",
              f"no declaran: {cob['no_declaran_horas']:,.0f}")

    # --- Las VARIACIONES de cada partición deben sumar la variación nacional -------------
    # Verificar solo los niveles no basta: un error puede aparecer en los deltas (o en un
    # gráfico que los muestre) sin romper las sumas de stock.
    d_nac = nac["delta_yoy"]["delta_o"]

    def suma_deltas(dic, campo="delta_o"):
        return sum(v[campo] for v in dic.values() if v.get(campo) is not None)

    check(abs(suma_deltas(comp) - d_nac) <= TOL_PERSONAS,
          "Δ composición por categoría suma la Δ nacional",
          f"{suma_deltas(comp) - d_nac:+.0f}")
    if "quiebre" in f:
        # Quiebre de definición (SON 2026, CIET 21): los dos períodos no son comparables.
        # Lo que se exige entonces es que NO haya variación publicada y que esté la razón.
        sin_delta = all("delta_o" not in f[k] for k in ("o_formal", "o_informal")) and \
            "delta_pp" not in f["tasa_ocupacion_informal"]
        check(sin_delta and bool(f["quiebre"]["variacion_interanual"].get("no_derivable")),
              "formalidad · a través del quiebre de definición no se publica variación",
              f"{f['quiebre']['definicion_hace_un_ano']} → {f['quiebre']['definicion_actual']}")
    else:
        check(abs((f["o_formal"]["delta_o"] + f["o_informal"]["delta_o"]) - d_nac) <= TOL_PERSONAS,
              "Δ formal + Δ informal = Δ nacional",
              f"{f['o_formal']['delta_o'] + f['o_informal']['delta_o'] - d_nac:+.0f}")
    for dim, obj in snap["cortes"].items():
        s = sum(g["delta_yoy"]["delta_o"] for g in obj["grupos"]
                if g.get("delta_yoy", {}).get("delta_o") is not None)
        check(abs(s - d_nac) <= TOL_PERSONAS, f"Δ corte '{dim}' suma la Δ nacional",
              f"{s - d_nac:+.0f}")
    if snap.get("ocupacion_ciuo08"):
        s = suma_deltas(snap["ocupacion_ciuo08"]["grupos"])
        check(abs(s - d_nac) <= TOL_PERSONAS, "Δ grupos CIUO-08 suma la Δ nacional",
              f"{s - d_nac:+.0f}")
    # Particiones con residuo: la suma cuadra al sumar la variación del residuo.
    if snap.get("educacion"):
        cob = snap["educacion"]["_cobertura"]
        if cob.get("delta_sin_dato_de_nivel") is not None:
            s = suma_deltas(snap["educacion"]["por_nivel"]) + cob["delta_sin_dato_de_nivel"]
            check(abs(s - d_nac) <= TOL_PERSONAS,
                  "Δ niveles educacionales + Δ sin dato = Δ nacional",
                  f"residuo {cob['delta_sin_dato_de_nivel']:+,.0f}")
    if snap.get("jornada"):
        cobj = snap["jornada"]["_cobertura"]
        if cobj.get("delta_no_declaran_horas") is not None:
            s = suma_deltas(snap["jornada"]["tramos"]) + cobj["delta_no_declaran_horas"]
            check(abs(s - d_nac) <= TOL_PERSONAS,
                  "Δ tramos de jornada + Δ no declaran = Δ nacional",
                  f"residuo {cobj['delta_no_declaran_horas']:+,.0f}")
    if des and nac["delta_yoy"].get("delta_do") is not None:
        d_do = nac["delta_yoy"]["delta_do"]
        s = suma_deltas(des["grupos"])
        check(abs(s - d_do) <= TOL_PERSONAS,
              "Δ cesantes + Δ primera vez = Δ desocupados", f"{s - d_do:+.0f}")
    if ram and ram["_cobertura"].get("delta_sin_rama_declarada") is not None:
        cobr = ram["_cobertura"]
        s = suma_deltas(ram["ramas"]) + cobr["delta_sin_rama_declarada"]
        check(abs(s - d_nac) <= TOL_PERSONAS,
              "Δ ramas + Δ sin rama declarada = Δ nacional",
              f"residuo {cobr['delta_sin_rama_declarada']:+,.0f}")

    # Flujos: cada fila de la matriz tiene que sumar 100 %, el enlace no puede ser mayor
    # que la muestra, y el último par tiene que llegar al release. Un par sin suficientes
    # enlaces NO se publica con matriz: se declara en `no_derivable`, y eso también se
    # comprueba, porque publicar una matriz de tres personas sería peor que no publicarla.
    fl_path = EVID / "flujos.json"
    if fl_path.exists():
        fl = json.load(open(fl_path, encoding="utf-8"))
        peor_fila, n_mat, malos = 0.0, 0, []
        for par in fl["pares"]:
            e = par["enlace"]
            if e["n_enlazados"] > e["n_muestra_base"]:
                malos.append(f"{par['desde']}-{par['hasta']}: más enlaces que muestra")
            tr = par.get("transiciones")
            clave = f"{par['desde']}-{par['hasta']}"
            if not tr:
                if clave not in fl["no_derivable"]:
                    malos.append(f"{clave}: sin matriz y sin declararse no derivable")
                continue
            for version in ("sin_ponderar", "ponderado_por_factor_del_ano_base"):
                for est, fila in tr[version].items():
                    suma = sum(v for k, v in fila.items()
                               if k.startswith("a_") and v is not None)
                    n_mat += 1
                    peor_fila = max(peor_fila, abs(suma - 100))
        check(not malos, "flujos · enlaces y pares declarados",
              "; ".join(malos) if malos else f"{len(fl['pares'])} pares")
        check(peor_fila < 0.05, "flujos · cada fila de la matriz suma 100 %",
              f"{n_mat} filas, peor desvío {peor_fila:.3f} pp")
        ult = fl["pares"][-1]
        check(ult["hasta"] == ano, "flujos · el último par llega al release",
              f"último par {ult['desde']}-{ult['hasta']}, release {ano}")
        # El sesgo de permanencia es el dato que hace citable la matriz: si falta, la
        # matriz queda sin su corrección y no debería publicarse.
        sin_sesgo = [f"{p['desde']}-{p['hasta']}" for p in fl["pares"]
                     if p.get("transiciones") and not p.get("sesgo_de_permanencia")]
        check(not sin_sesgo, "flujos · toda matriz publicada declara su sesgo de permanencia",
              "; ".join(sin_sesgo) if sin_sesgo else "ninguna sin declarar")

        # Flujos a tres meses. Mismas comprobaciones que el par anual, más dos propias del
        # horizonte corto. La primera es el centinela del enlace: el panel de la ENE revisita
        # cada TRES meses y nada más, así que si aparece un solo enlace a otro desfase es que
        # el merge está cruzando trimestres que no se corresponden, y la matriz saldría
        # plausible estando mal. La segunda es estructural: a tres meses cae menos gente que
        # a doce, así que la permanencia tiene que ser mayor; si se invierte, los dos bloques
        # están leyendo poblaciones distintas.
        t3 = fl.get("tres_meses")
        if t3:
            peor3, n3, malos3 = 0.0, 0, []
            for par in t3["pares"]:
                e = par["enlace"]
                if e["n_enlazados"] > e["n_muestra_base"]:
                    malos3.append(f"{par['etiqueta']}: más enlaces que muestra")
                tr = par.get("transiciones")
                if not tr:
                    if par["etiqueta"] not in t3["no_derivable"]:
                        malos3.append(f"{par['etiqueta']}: sin matriz y sin declararse no derivable")
                    continue
                if not par.get("sesgo_de_permanencia"):
                    malos3.append(f"{par['etiqueta']}: matriz sin sesgo de permanencia")
                for version in ("sin_ponderar", "ponderado_por_factor_del_periodo_base"):
                    for est, fila in tr[version].items():
                        suma = sum(v for k, v in fila.items()
                                   if k.startswith("a_") and v is not None)
                        n3 += 1
                        peor3 = max(peor3, abs(suma - 100))
                q = par.get("quienes_entran_al_empleo")
                if q:
                    orig = sum(v for v in q["origen_de_los_que_entran_pct"].values()
                               if v is not None)
                    if abs(orig - 100) > 0.05:
                        malos3.append(f"{par['etiqueta']}: el origen de los entrantes suma {orig}")
                    for cual in ("perfil_de_los_que_entran", "perfil_de_los_que_siguen_ocupados"):
                        for version, perfil in q[cual].items():
                            if not perfil:
                                continue
                            tot = sum(v for v in perfil["categoria_pct"].values()
                                      if v is not None)
                            tot += perfil["sin_categoria_declarada_pct"] or 0
                            if abs(tot - 100) > 0.05:
                                malos3.append(
                                    f"{par['etiqueta']}/{cual}/{version}: categorías suman {tot}")
            check(not malos3, "flujos 3m · enlaces, pares y composiciones declaradas",
                  "; ".join(malos3) if malos3 else f"{len(t3['pares'])} pares")
            check(peor3 < 0.05, "flujos 3m · cada fila de la matriz suma 100 %",
                  f"{n3} filas, peor desvío {peor3:.3f} pp")
            check(t3["enlaces_descartados_por_desfase"] == 0,
                  "flujos 3m · todo enlace está a exactamente tres meses",
                  f"{t3['enlaces_descartados_por_desfase']} enlaces fuera de desfase")
            # El otro centinela, y el que sostiene la afirmación de que NO existe flujo
            # mensual: el panel revisita cada tres meses, así que el reenlace en un desfase
            # que no sea múltiplo de tres tiene que ser cero. Se mide sobre los seis meses
            # contiguos del par, no se transcribe, para que un cambio de operativo del INE
            # aparezca aquí en vez de dejar una tabla vieja mintiendo en la evidencia.
            re3 = t3["reenlace_por_desfase"]["pct_por_desfase_en_meses"]
            no_multiplos = {k: v["pct"] for k, v in re3.items()
                            if int(k) % 3 != 0 and v["pct"]}
            check(not no_multiplos,
                  "flujos 3m · solo reenlaza en desfases múltiplos de tres meses",
                  f"desfases no múltiplos con reenlace: {no_multiplos}" if no_multiplos
                  else f"cero en {sorted(k for k in re3 if int(k) % 3)} meses, "
                       f"{re3['3']['pct']} % a tres meses")
            u3 = t3["pares"][-1]
            check(u3["ano"] == ano and u3["mes_central_destino"] == fl["mes_central"],
                  "flujos 3m · el último par llega al release",
                  f"{u3['etiqueta']}, destino mes central {u3['mes_central_destino']}, "
                  f"release {ano}-{fl['mes_central']:02d}")
            p3 = u3["enlace"]["pct_permanencia"]
            p12 = fl["pares"][-1]["enlace"]["pct_permanencia"]
            check(p3 > p12, "flujos 3m · la permanencia supera la del par anual",
                  f"3 meses {p3} % contra 12 meses {p12} %")

        # Trayectorias: lo que puede fallar en silencio aquí NO es una suma, es el ENLACE.
        # Si la búsqueda por desfase cruzara personas distintas, las secuencias saldrían
        # igual de plausibles —sumarían 100 %, tendrían forma de secuencia— y describirían a
        # nadie. Los centinelas son dos: la permanencia tiene que DECAER al exigir más
        # puntos, y el reenlace tiene que decaer con el desfase en cada año. Las dos cosas
        # son necesarias si el panel es lo que dice ser, y las dos se rompen si el enlace
        # está mal.
        tr = fl.get("trayectorias")
        if tr:
            n_pt = tr["puntos"]
            malosT, n_seq, peorT = [], 0, 0.0
            no_decae, mal_secuencia = [], []
            letras = set(k for k in tr["glosario_de_estados"] if len(k) == 1)
            for v_ in tr["ventanas"]:
                e = v_["enlace"]
                et = v_["etiqueta"]
                if e["n_trayectorias_completas"] > e["n_muestra_destino"]:
                    malosT.append(f"{et}: más trayectorias que muestra")
                perm = e["permanencia_por_puntos_exigidos_pct"]
                seq_perm = [perm[str(k)] for k in range(2, n_pt + 1) if perm.get(str(k))]
                if any(a < b for a, b in zip(seq_perm, seq_perm[1:])):
                    no_decae.append(f"{et}: {perm}")
                if perm.get(str(n_pt)) is not None and e["pct_del_destino"] is not None:
                    if abs(perm[str(n_pt)] - e["pct_del_destino"]) > 0.02:
                        malosT.append(f"{et}: exigir {n_pt} puntos no da el total publicado")
                if not v_.get("secuencias"):
                    if et not in tr["no_derivable"]:
                        malosT.append(f"{et}: sin secuencias y sin declararse no derivable")
                    continue
                s = v_["secuencias"]
                if s["distintas_observadas"] > s["posibles"]:
                    malosT.append(f"{et}: más secuencias distintas que posibles")
                acum = 0.0
                for item in s["mas_frecuentes"]:
                    n_seq += 1
                    if len(item["secuencia"]) != n_pt or set(item["secuencia"]) - letras:
                        mal_secuencia.append(f"{et}/{item['secuencia']}")
                    acum += item["pct"]
                    esperado = 100 * item["n"] / e["n_trayectorias_completas"]
                    peorT = max(peorT, abs(esperado - item["pct"]))
                if acum > 100.05:
                    malosT.append(f"{et}: las secuencias publicadas suman {acum:.2f} %")
                est = v_["estabilidad"]
                tot = sum(x for x in est["cambios_de_estado_pct"].values() if x is not None)
                if abs(tot - 100) > 0.05:
                    malosT.append(f"{et}: los cambios de estado suman {tot}")
                if abs(est["cambios_de_estado_pct"]["0"]
                       - est["mismo_estado_en_todos_los_puntos_pct"]) > 0.02:
                    malosT.append(f"{et}: cero cambios ≠ mismo estado en todos los puntos")
                # Necesario por construcción: haber pasado por la desocupación alguna vez no
                # puede ser menos que estarlo en el último punto. Si se invierte, la
                # secuencia no se está leyendo en el orden que declara el glosario.
                ex = v_["exposicion_contra_la_foto"]
                if (ex["paso_por_la_desocupacion_alguna_vez_pct"]
                        < ex["desocupado_en_el_ultimo_punto_pct"] - 0.01):
                    malosT.append(f"{et}: la exposición es menor que la foto")
                rf = v_.get("retencion_de_formalidad")
                if rf and "no_derivable" not in rf:
                    sfm = (rf["formal_en_todos_los_puntos_pct"]
                           + rf["informal_en_todos_los_puntos_pct"]
                           + rf["cambio_de_formalidad_alguna_vez_pct"])
                    if abs(sfm - 100) > 0.05:
                        malosT.append(f"{et}: la retención de formalidad suma {sfm}")
                pc = v_.get("persistencia_de_categoria")
                if pc:
                    spc = sum(x for x in pc["categorias_distintas_pct"].values()
                              if x is not None)
                    if abs(spc - 100) > 0.05:
                        malosT.append(f"{et}: las categorías distintas suman {spc}")
                h = v_.get("historia_de_los_ocupados_del_ultimo_punto")
                if h:
                    s0 = sum(x for x in h["estado_en_el_primer_punto_pct"].values()
                             if x is not None)
                    if abs(s0 - 100) > 0.05:
                        malosT.append(f"{et}: el estado del primer punto suma {s0}")
                    sr = sum(x for x in h["racha_ocupada_hacia_atras_pct"]["por_puntos"].values()
                             if x is not None)
                    if abs(sr - 100) > 0.05:
                        malosT.append(f"{et}: la racha ocupada suma {sr}")
                    en = h.get("entran_en_el_ultimo_tramo")
                    if en:
                        so = sum(x for x in en["origen_pct"].values() if x is not None)
                        if abs(so - 100) > 0.05:
                            malosT.append(f"{et}: el origen de los entrantes suma {so}")
                        # La regla del ADR-0005: el perfil de los entrantes NUNCA va solo.
                        if not en.get("perfil_de_los_ocupados_en_todos_los_puntos"):
                            malosT.append(f"{et}: entrantes sin perfil de contraste")
                        for cual in ("perfil_de_los_que_entran",
                                     "perfil_de_los_ocupados_en_todos_los_puntos"):
                            for version, perfil in (en[cual] or {}).items():
                                if not perfil:
                                    continue
                                tc = sum(x for x in perfil["categoria_pct"].values()
                                         if x is not None)
                                tc += perfil["sin_categoria_declarada_pct"] or 0
                                if abs(tc - 100) > 0.05:
                                    malosT.append(
                                        f"{et}/{cual}/{version}: categorías suman {tc}")
            check(not malosT, "trayectorias · ventanas, enlaces y composiciones declaradas",
                  "; ".join(malosT[:3]) if malosT else f"{len(tr['ventanas'])} ventanas")
            check(not no_decae,
                  "trayectorias · la permanencia decae al exigir más puntos del panel",
                  "; ".join(no_decae[:2]) if no_decae
                  else f"{len(tr['ventanas'])} ventanas con decaimiento monótono")
            check(not mal_secuencia,
                  "trayectorias · cada secuencia tiene un estado por punto y del glosario",
                  "; ".join(mal_secuencia[:3]) if mal_secuencia
                  else f"{n_seq} secuencias de {n_pt} caracteres en "
                       f"{sorted(letras)}")
            check(peorT < 0.02, "trayectorias · el n de cada secuencia cuadra con su %",
                  f"peor desvío {peorT:.4f} pp")
            # El reenlace tiene que decaer con el desfase DENTRO de cada año. Si en algún año
            # el reenlace a doce meses supera al de tres, el enlace está cruzando personas:
            # nadie puede reaparecer más veces a mayor distancia.
            re_ano = tr["comparabilidad_entre_ventanas"]["reenlace_por_desfase_y_ano_pct"]
            invertidos = []
            for y, fila in re_ano.items():
                vals = [fila[k] for k in ("3m", "6m", "9m", "12m") if fila.get(k) is not None]
                if any(a < b - 0.05 for a, b in zip(vals, vals[1:])):
                    invertidos.append(f"{y}: {fila}")
            check(not invertidos,
                  "trayectorias · el reenlace decae con el desfase en cada año",
                  "; ".join(invertidos[:2]) if invertidos
                  else f"{len(re_ano)} años, de {min(f['3m'] for f in re_ano.values())} % a "
                       f"{max(f['3m'] for f in re_ano.values())} % a tres meses")
            uT = tr["ventanas"][-1]
            check(uT["ano"] == ano and tr["mes_central_destino"] == fl["mes_central"],
                  "trayectorias · la última ventana llega al release",
                  f"{uT['etiqueta']}, destino mes central {tr['mes_central_destino']}, "
                  f"release {ano}-{fl['mes_central']:02d}")
            # Los desfases son los del panel: múltiplos de tres, en orden cronológico, y el
            # último punto es el trimestre del release (desfase cero).
            lags = tr["desfases_en_meses"]
            check(lags == sorted(lags, reverse=True) and lags[-1] == 0
                  and all(x % 3 == 0 for x in lags) and len(lags) == n_pt,
                  "trayectorias · los puntos van en orden cronológico cada tres meses",
                  f"desfases {lags}")

    # Precisión: los intervalos tienen que colgar de las MISMAS cifras que publica la capa,
    # y el efecto de diseño tiene que ser mayor que 1. Ese último chequeo es el centinela:
    # si alguien calcula la varianza ignorando estratos y conglomerados, los intervalos
    # salen igual de plausibles pero más angostos, y el deff cae a ~1.
    pr_path = EVID / "precision.json"
    if pr_path.exists():
        pr = json.load(open(pr_path, encoding="utf-8"))
        if pr.get("disponible"):
            peor = max(abs(pr["nacional"][k]["valor_pct"] - nac[k])
                       for k in ("td", "tp", "to") if pr["nacional"].get(k))
            check(peor < 0.02, "precisión · las tasas nacionales son las mismas de la capa",
                  f"peor desvío {peor:.4f} pp")
            peor_c, cual = 0.0, None
            for dim, grupos in pr["cortes"].items():
                pub = {g["clave"]: g for g in snap["cortes"][dim]["grupos"]}
                for g in grupos:
                    if g["clave"] not in pub:
                        continue
                    for ind in ("td", "tp", "to"):
                        if not g.get(ind):
                            continue
                        d = abs(g[ind]["valor_pct"] - pub[g["clave"]][ind])
                        if d > peor_c:
                            peor_c, cual = d, f"{dim}/{g['clave']}/{ind}"
            check(peor_c < 0.02, "precisión · las tasas por grupo son las mismas de los cortes",
                  f"peor desvío {peor_c:.4f} pp ({cual})")

            # Los tres indicadores tienen que estar en TODO grupo: si la TP y la TO
            # quedan solo a nivel nacional, una afirmación como «la participación
            # femenina marcó un récord» se queda sin margen y hay que declararla no
            # derivable — que es lo que pasó en la auditoría del 27-11-2026.
            incompletos = [f"{dim}/{g['clave']}" for dim, grupos in pr["cortes"].items()
                           for g in grupos
                           if any(not g.get(x) for x in
                                  ("td", "tp", "to", "variacion_td", "variacion_tp",
                                   "variacion_to"))]
            check(not incompletos,
                  "precisión · cada grupo trae los tres indicadores con su variación",
                  "; ".join(incompletos[:3]) if incompletos
                  else f"{sum(len(v) for v in pr['cortes'].values())} grupos × (td, tp, to)")

            # CENTINELA DEL DENOMINADOR. La TD de un grupo va sobre su FUERZA DE TRABAJO
            # y la TP y la TO sobre su POBLACIÓN EN EDAD DE TRABAJAR. Con el denominador
            # equivocado las tasas siguen siendo plausibles y los errores también; lo que
            # no puede sobrevivir al cambio es el recuento de casos, porque la fuerza de
            # trabajo de un grupo es un subconjunto ESTRICTO de su PET (siempre hay
            # inactivos). Si el n de la TP coincide con el de la TD, el denominador es el
            # de la TD.
            malos_n = []
            for dim, grupos in pr["cortes"].items():
                for g in grupos:
                    if g["tp"]["n_muestral"] != g["to"]["n_muestral"]:
                        malos_n.append(f"{dim}/{g['clave']}: TP y TO no comparten el n de la PET")
                    if g["tp"]["n_muestral"] <= g["td"]["n_muestral"]:
                        malos_n.append(f"{dim}/{g['clave']}: el n de la TP no supera el de la TD "
                                       f"({g['tp']['n_muestral']} contra {g['td']['n_muestral']})")
                    if g["tp"]["n_muestral"] >= pr["nacional"]["tp"]["n_muestral"]:
                        malos_n.append(f"{dim}/{g['clave']}: el n de la TP alcanza el nacional")
            check(not malos_n,
                  "precisión · el denominador de TP y TO es la PET del grupo, no su fuerza de trabajo",
                  "; ".join(malos_n[:3]) if malos_n else "n(TP) = n(TO) > n(TD) en todo grupo")

            # Un grupo es una submuestra, así que su variación debería traer un intervalo
            # MÁS ANCHO que el nacional. La regla vale para todo grupo que sea una tajada
            # de la muestra, y NO para uno que la cubre casi entera: Chileno/a es el 95 %
            # de la muestra, y su TP (60,5 %) es 20 pp más baja que la de los extranjeros
            # (80,6 %), que además están concentrados en pocos conglomerados. La varianza
            # de COMPOSICIÓN que ese 5 % le mete a la cifra nacional pesa más que lo que
            # los chilenos pierden al quedarse sin él, así que su intervalo sale más
            # angosto (0,70 contra 0,75 pp). Se verificó en cada año con diseño, de 2022 a
            # 2026: no es un desvío del release, es cómo se comporta el estimador. En la
            # TD, donde la brecha entre los dos grupos es chica, el efecto no aparece.
            # El umbral deja fuera solo ese caso (el grupo siguiente es el 54 % de la muestra).
            n_nac = pr["nacional"]["tp"]["n_muestral"]
            angostos = []
            for dim, grupos in pr["cortes"].items():
                for g in grupos:
                    if g["tp"]["n_muestral"] > 0.90 * n_nac:
                        continue
                    for ind in ("tp", "to"):
                        mg = g[f"variacion_{ind}"]["margen_pp"]
                        mn = pr["nacional"][ind]["variacion"]["margen_pp"]
                        if mg <= mn:
                            angostos.append(f"{dim}/{g['clave']}/{ind}: {mg} contra {mn} nacional")
            check(not angostos,
                  "precisión · la variación de TP y TO de un grupo es más ancha que la nacional",
                  "; ".join(angostos[:3]) if angostos
                  else "toda submuestra bajo el 90 % de la muestra")
            deff = pr["nacional"]["td"].get("deff")
            check(deff is not None and deff > 1.2,
                  "precisión · el efecto de diseño supera 1 (la muestra es por conglomerados)",
                  f"deff = {deff}")
            malos = []
            for dim, grupos in pr["cortes"].items():
                for g in grupos:
                    for ind in ("td", "tp", "to"):
                        r = g.get(ind)
                        if not r:
                            continue
                        lo, hi = r["ic95_pp"]
                        if not (lo <= r["valor_pct"] <= hi):
                            malos.append(f"{dim}/{g['clave']}/{ind}: el IC no contiene la estimación")
                        if r["gl"] <= 0:
                            malos.append(f"{dim}/{g['clave']}/{ind}: grados de libertad no positivos")
            check(not malos, "precisión · cada intervalo contiene su estimación",
                  "; ".join(malos[:3]) if malos
                  else f"{sum(len(v) for v in pr['cortes'].values())} grupos × (td, tp, to)")
            # La variación conservadora NUNCA puede ser más angosta que la del año vigente solo.
            estrechos = []
            for dim, grupos in pr["cortes"].items():
                for g in grupos:
                    for ind in ("td", "tp", "to"):
                        v = g.get(f"variacion_{ind}")
                        if v and g.get(ind) and v["se_pp"] < g[ind]["se_pp"] - 1e-9:
                            estrechos.append(f"{dim}/{g['clave']}/{ind}")
            check(not estrechos, "precisión · el error de la variación no es menor que el del nivel",
                  "; ".join(estrechos[:3]) if estrechos else "ninguno")

    # Hallazgos: refs y caveats resolubles
    hal = json.load(open(CONO / "hallazgos" / "hallazgos.json", encoding="utf-8"))
    glosario = hal["esquema"]["caveats"]["glosario"]

    # Los caveats con slug viven en DOS archivos, no solo en hallazgos.json: el contrato
    # (indicadores.json) también los usa. Esta comprobación miraba solo el primero, y por eso
    # `escala-tabla-dependiente` estuvo sin glosa sin que nada lo notara — justo el caveat que
    # evita un error de factor 100 al leer las tasas. Un consumidor que no puede expandir un
    # slug muestra el slug crudo o, peor, se come la advertencia.
    ind = json.load(open(CONO / "indicadores.json", encoding="utf-8"))
    def slugs_de(caveats):
        return {c for c in (caveats or []) if " " not in c}
    slugs = set()
    for h in hal["hallazgos"]:
        slugs |= slugs_de(h.get("caveats"))
    for v in ind["indicadores"].values():
        slugs |= slugs_de(v.get("caveats"))
    check(slugs <= set(glosario),
          "todos los slugs de caveats están glosados (hallazgos + indicadores)",
          f"sin glosa: {sorted(slugs - set(glosario)) or 'ninguno'}")

    # Y que el catálogo no defina dos veces el mismo indicador con nombres distintos:
    # al documentar la sobrecalificación se agregó `desajuste_educativo` existiendo ya
    # `tasa_desajuste_educativo`, con la misma fórmula y la misma fuente.
    formulas = {}
    for k, v in ind["indicadores"].items():
        # ojo: no reusar `f` — en este scope `f` es snap["formalidad"] y el bloque B
        # lo necesita más abajo. Pisarlo aquí abortaba el validador antes de terminar.
        norm = (v.get("formula") or "").replace(" ", "").replace("×", "*")
        if norm:
            formulas.setdefault(norm, []).append(k)
    dup = {norm: ks for norm, ks in formulas.items() if len(ks) > 1}
    check(not dup, "ningún indicador está definido dos veces",
          f"fórmulas repetidas: {sorted(v for ks in dup.values() for v in ks) or 'ninguna'}")
    check(all(h.get("vigencia") and h.get("confianza") for h in hal["hallazgos"]),
          "todos los hallazgos declaran vigencia y confianza")

    # ---------------------------------------------------------------- B
    print("\nB. Base vs microdatos (recómputo independiente, ponderado por fact_cal)")
    micro_path = MICRO_DIR / f"ene-{mes:02d}-{MESES[mes]}.parquet"
    m = pd.read_parquet(micro_path)
    s = m[(m.ano_trimestre == ano) & (m.edad >= 15)]
    w = s.fact_cal
    r = {"pet": w.sum(), "o": w[s.activ == 1].sum(), "do": w[s.activ == 2].sum()}
    r["ft"] = r["o"] + r["do"]
    for k in ("pet", "ft", "o", "do"):
        check(abs(r[k] - nac[k]) <= TOL_PERSONAS, f"nacional · {k}",
              f"micro={r[k]:,.0f} pack={nac[k]:,.0f}")

    oc = s[s.activ == 1]
    rec_cat = oc.assign(_c=oc.categoria_ocupacion.map(CATEGORIA)).groupby("_c").fact_cal.sum()
    peor = max(abs(rec_cat.get(k, 0) - v["o"]) for k, v in comp.items())
    check(peor <= TOL_PERSONAS, "composición por categoría", f"peor desvío {peor:.1f}")

    inf = w[(s.activ == 1) & (s.ocup_form == 2)].sum()
    check(abs(inf - f["o_informal"]["o"]) <= TOL_PERSONAS, "ocupados informales",
          f"micro={inf:,.0f} pack={f['o_informal']['o']:,.0f}")

    if des:
        for clave, cod in (("cesantes", 8), ("busca_trabajo_primera_vez", 9)):
            v = w[s.cae_especifico == cod].sum()
            pk = des["grupos"][clave]["o"]
            check(abs(v - pk) <= TOL_PERSONAS, f"desocupados · {clave}",
                  f"micro={v:,.0f} pack={pk:,.0f}")

    if vc:
        dep_m = w[(s.activ == 1) & (s.categoria_ocupacion.between(3, 6))].sum()
        check(abs(dep_m - vc["denominador"]["dependientes"]) <= TOL_PERSONAS,
              "vínculo · universo de dependientes",
              f"micro={dep_m:,.0f} pack={vc['denominador']['dependientes']:,.0f}")
        oc_dep = s[(s.activ == 1) & (s.categoria_ocupacion.between(3, 6))]
        casos = (("contrato_escrito", "con_contrato_escrito", "b8", 1),
                 ("contrato_escrito", "sin_contrato_escrito", "b8", 2),
                 ("duracion", "plazo_definido", "b9", 1),
                 ("duracion", "plazo_indefinido", "b9", 2))
        peor, cual = 0.0, None
        for bloque, clave, var, cod in casos:
            rec = oc_dep.fact_cal[oc_dep[var] == cod].sum()
            pk = vc[bloque][clave]["personas"]
            if abs(rec - pk) > peor:
                peor, cual = abs(rec - pk), clave
        check(peor <= TOL_PERSONAS, "vínculo contractual desde b8/b9",
              f"peor desvío {peor:.1f} ({cual})")

    # La rama se recomputa desde `b14_rev4cl_caenes`. NO desde `r_p_rev4cl_caenes`:
    # son variables distintas (coinciden en 90,4% de las filas) y solo b14 reproduce
    # el boletín del INE. Este chequeo existe para que ese cambio no se revierta en
    # silencio: con r_p el bloque sigue sumando bien y las cifras siguen siendo
    # plausibles, pero ya no son las que publica el INE.
    if ram:
        peor, peor_rama = 0.0, None
        for clave, v in ram["ramas"].items():
            cod = int(clave[1:])
            rec = w[(s.activ == 1) & (s.b14_rev4cl_caenes == cod)].sum()
            if abs(rec - v["o"]) > peor:
                peor, peor_rama = abs(rec - v["o"]), clave
        check(peor <= TOL_PERSONAS, "rama de actividad desde b14_rev4cl_caenes",
              f"peor desvío {peor:.1f} ({peor_rama})")

        # Los casos muestrales son el n que decide si una celda de rama se puede leer, así
        # que tienen que contar EXACTAMENTE los mismos ocupados que los niveles: si alguien
        # cambia el universo de uno y no del otro, el JSON seguiría pareciendo correcto.
        ocupados_en_muestra = int((s.activ == 1).sum())
        suma_casos = sum(v["casos_muestrales"] or 0 for v in ram["ramas"].values())
        suma_casos += cobr.get("casos_sin_rama_declarada") or 0
        check(suma_casos == ocupados_en_muestra,
              "casos muestrales por rama = ocupados de la muestra",
              f"{suma_casos} contra {ocupados_en_muestra}")

    def bin_edad(df):
        out = pd.Series(index=df.index, dtype=object)
        for lo, hi, lab in GRUPOS_EDAD:
            out[(df.edad >= lo) & (df.edad <= hi)] = lab
        return out

    claves = {
        "sexo": s.sexo.map({1: "Hombre", 2: "Mujer"}),
        "edad": bin_edad(s),
        "region": s.region.map(REGION),
        "nacionalidad": s.nacionalidad.apply(
            lambda x: "Chileno/a" if x == 152 else ("Extranjero/a" if pd.notna(x) else None)),
    }
    for dim, clave in claves.items():
        tmp = s.assign(_g=clave)
        peor = 0.0
        for g in snap["cortes"][dim]["grupos"]:
            sub = tmp[tmp._g == g["clave"]]
            ww = sub.fact_cal
            peor = max(peor, abs(ww[sub.activ == 1].sum() - g["o"]),
                       abs(ww[sub.activ == 2].sum() - g["do"]),
                       abs(len(sub) - g["n"]))
        check(peor <= TOL_PERSONAS, f"corte '{dim}' (O, DO y n)", f"peor desvío {peor:.1f}")

    # --- precisión de TP y TO por corte, recomputada desde los microdatos
    # Esta implementación de la varianza está escrita APARTE a propósito: si importara la
    # del generador, un error en esa función se validaría contra sí mismo y el recómputo
    # no probaría nada. La fórmula es la del INE (Taylor + ultimate cluster) porque es la
    # que corresponde al diseño; lo que es independiente es el código que la aplica.
    #
    # El error que esto atrapa es el DENOMINADOR: la TP y la TO de un grupo van sobre su
    # POBLACIÓN EN EDAD DE TRABAJAR, no sobre su fuerza de trabajo. Con el denominador de
    # la TD las dos tasas salen más altas de lo que son y sus errores más chicos, y nada
    # en el JSON se ve raro.
    if pr_path.exists() and pr.get("disponible") and "conglomerado" in s.columns:

        def razon_con_se(sub, num, den, dom):
            """Razón ponderada y su error estándar en pp, bajo estratos y conglomerados."""
            w = sub.fact_cal.to_numpy(dtype=float)
            y = np.asarray(num, dtype=float) * dom
            x = np.asarray(den, dtype=float) * dom
            tot_x = float((w * x).sum())
            R = float((w * y).sum()) / tot_x
            lin = pd.DataFrame({"h": sub.estrato.to_numpy(),
                                "c": sub.conglomerado.to_numpy(),
                                "t": w * (y - R * x) / tot_x})
            por_cong = lin.groupby(["h", "c"], sort=False, as_index=False).t.sum()
            var = 0.0
            for _, blo in por_cong.groupby("h", sort=False):
                n_h = len(blo)
                if n_h > 1:
                    var += n_h / (n_h - 1) * float(((blo.t - blo.t.mean()) ** 2).sum())
            return 100 * R, 100 * math.sqrt(var), int((x > 0).sum())

        ocup = (s.activ == 1).to_numpy(dtype=float)
        deso = (s.activ == 2).to_numpy(dtype=float)
        pet = np.ones(len(s), dtype=float)          # ← el denominador de TP y TO
        ft = ocup + deso                            # ← el denominador de la TD
        razones = {"tp": (ft, pet), "to": (ocup, pet), "td": (deso, ft)}
        peor_se, cual_se, peor_val, cual_val, peor_n, cual_n = 0.0, None, 0.0, None, 0, None
        comparados = 0
        for dim, clave in claves.items():
            pub = {g["clave"]: g for g in pr["cortes"][dim]}
            for cl, g in pub.items():
                dom = (clave == cl).to_numpy()
                for ind in ("tp", "to"):
                    num, den = razones[ind]
                    val, se, n = razon_con_se(s, num, den, dom)
                    comparados += 1
                    if abs(se - g[ind]["se_pp"]) > peor_se:
                        peor_se, cual_se = abs(se - g[ind]["se_pp"]), f"{dim}/{cl}/{ind}"
                    if abs(val - g[ind]["valor_pct"]) > peor_val:
                        peor_val, cual_val = abs(val - g[ind]["valor_pct"]), f"{dim}/{cl}/{ind}"
                    if abs(n - g[ind]["n_muestral"]) > peor_n:
                        peor_n, cual_n = abs(n - g[ind]["n_muestral"]), f"{dim}/{cl}/{ind}"
        check(peor_se < 0.002,
              "precisión · el error estándar de TP y TO por corte se recomputa desde los microdatos",
              f"{comparados} celdas, peor desvío {peor_se:.5f} pp ({cual_se})")
        check(peor_val < 0.02,
              "precisión · el nivel de TP y TO por corte se recomputa desde los microdatos",
              f"peor desvío {peor_val:.5f} pp ({cual_val})")
        check(peor_n == 0,
              "precisión · los casos muestrales de TP y TO por corte son los de la PET del grupo",
              f"peor desvío {peor_n} casos ({cual_n})" if peor_n else "exactos")

    # ---------------------------------------------------------------- C
    print("\nC. Base vs boletines publicados por el INE")
    ref_path = CONO / "referencia-ine.json"
    if not ref_path.exists():
        print("  (sin referencia-ine.json: se omite)")
    else:
        ref = json.load(open(ref_path, encoding="utf-8"))["releases"]
        if release not in ref:
            print(f"  ⚠ el release {release} no está en referencia-ine.json — "
                  "agregar las cifras del boletín para validarlo")
        else:
            r0 = ref[release]
            print(f"  (boletín n°{r0['boletin']}, {r0['trimestre']})")
            for k, v in r0["niveles"].items():
                pack_v = nac.get(k) if k in nac else (
                    f["o_informal"]["o"] if k == "o_informal" else None)
                if pack_v is None:
                    continue
                check(abs(pack_v - v) <= TOL_PERSONAS, f"nivel · {k}",
                      f"INE={v:,} pack={pack_v:,.0f}")
            tasas = {"td": nac["td"], "tp": nac["tp"], "to": nac["to"],
                     "toi": f["tasa_ocupacion_informal"]["toi"]}
            sexo = {g["clave"]: g for g in snap["cortes"]["sexo"]["grupos"]}
            tasas["td_mujeres"] = sexo["Mujer"]["td"]
            tasas["td_hombres"] = sexo["Hombre"]["td"]
            for k, v in r0["tasas"].items():
                if k in tasas:
                    check(abs(tasas[k] - v) < TOL_TASA, f"tasa · {k}",
                          f"INE={v} pack={tasas[k]}")
            # Rama: el boletín publica la variación a doce meses en %, no niveles.
            # Es el contraste que detectó que la base usaba la variable CAENES
            # equivocada (`r_p_` en vez de `b14_`): con la otra variable estas
            # siete cifras no cuadran y el bloque igual suma bien.
            if ram and r0.get("rama_variaciones_12m_pct"):
                for clave, v in r0["rama_variaciones_12m_pct"].items():
                    pk = ram["ramas"].get(clave, {}).get("delta_rel_o")
                    if pk is None:
                        continue
                    check(abs(pk - v) < TOL_TASA,
                          f"rama · Δ12m {ram['ramas'][clave]['etiqueta'][:34]}",
                          f"INE={v}% pack={pk}%")
                for clave, d in (r0.get("rama_variaciones_12m_pct_no_reconcilia") or {}).items():
                    pk = ram["ramas"].get(clave, {}).get("delta_rel_o")
                    print(f"  · brecha conocida y no resuelta · rama {clave}: "
                          f"INE={d['ine']}% base={pk}% (ver referencia-ine.json)")

    # --- ancla externa del vínculo contractual (documento de trabajo del INE)
    # «Mirada conceptual y analítica a los asalariados públicos» (n°1, mayo 2018) publica:
    # con contrato escrito, 98,1 % de los asalariados públicos en el trimestre EFM 2018.
    # Es la única cifra publicada que encontramos para identificar b8, y por eso se verifica
    # en cada corrida aunque sea de otro trimestre: si cambia, la variable dejó de ser la que
    # creemos (ADR-0004). No es el release vigente: es un punto fijo de la serie.
    efm = MICRO_DIR / "ene-02-efm.parquet"
    if efm.exists():
        e = pd.read_parquet(efm, columns=["ano_trimestre", "activ", "categoria_ocupacion",
                                          "b8", "fact_cal"])
        e = e[(e.ano_trimestre == 2018) & (e.activ == 1) & (e.categoria_ocupacion == 4)]
        if len(e):
            pct = 100 * e.fact_cal[e.b8 == 1].sum() / e.fact_cal.sum()
            check(abs(pct - 98.1) < 0.1,
                  "vínculo · asalariados públicos con contrato escrito, EFM 2018",
                  f"INE=98.1% base={pct:.2f}%")

    # --- serie con ajuste estacional (referencia externa, archivo hermano)
    # El ajuste lo calcula el INE y no se puede recomputar aquí. Lo que SÍ se puede
    # verificar es la transcripción: la columna sin ajustar de cada magnitud debe
    # reproducir `ft`, `o` y `do` de la tabla integrada. Si eso coincide, el ajuste opera
    # sobre el mismo universo que mide este repo; si no, la transcripción está desplazada
    # (el error clásico es el rótulo "Dic - Feb", que el INE fecha por su mes central).
    # Se contrastan las TRES magnitudes, y el desvío declarado se comprueba trimestre a
    # trimestre: una tolerancia holgada taparía justo lo que hay que vigilar.
    AE_MAG = {"ft": "fuerza de trabajo", "o": "personas ocupadas",
              "do": "personas desocupadas"}
    ae_path = CONO / "referencia-ine-ajuste-estacional.json"
    if not ae_path.exists():
        print("  (sin referencia-ine-ajuste-estacional.json: se omite)")
    elif not INTEGRADO.exists():
        print("  (sin tabla integrada: se omite el contraste del ajuste estacional)")
    else:
        ae = json.load(open(ae_path, encoding="utf-8"))
        serie = ae["serie"]
        ti = pd.read_parquet(INTEGRADO,
                             columns=["ano_trimestre", "mes_central", *AE_MAG])
        tabla = {(int(r.ano_trimestre), int(r.mes_central)):
                 {k: float(getattr(r, k)) for k in AE_MAG} for r in ti.itertuples()}
        pares = [(d, tabla[(d["ano_trimestre"], d["mes_central"])]) for d in serie
                 if (d["ano_trimestre"], d["mes_central"]) in tabla]
        check(len(pares) == len(serie),
              "ajuste estacional · todo punto del INE tiene pareja en la tabla integrada",
              f"{len(pares)} de {len(serie)}")

        campos = [f"{k}_{c}" for k in AE_MAG for c in ("sin_ajustar", "ajustada")]
        faltan = [c for c in campos if any(c not in d for d in serie)]
        check(not faltan,
              "ajuste estacional · las tres magnitudes están en toda la serie",
              f"{len(campos)} campos × {len(serie)} trimestres"
              + (f" · faltan {faltan}" if faltan else ""))

        if faltan:
            print("  (faltan campos en la serie: se omite el contraste por magnitud)")
        elif pares:
            for k, nombre in AE_MAG.items():
                desv = [(abs(d[f"{k}_sin_ajustar"] - t[k]),
                         (d["ano_trimestre"], d["mes_central"])) for d, t in pares]
                peor = max(x for x, _ in desv)
                check(peor <= TOL_PLANILLA,
                      f"ajuste estacional · {nombre} sin ajustar reproduce la tabla integrada",
                      f"{len(pares)} trimestres, peor desvío {peor:.1f} personas")
                # El desvío que supera una persona está declarado en el archivo, trimestre
                # por trimestre. Si aparece uno nuevo, falla aquí y no se diluye en la
                # tolerancia; si el declarado desaparece, también, porque ya no es cierto.
                sobre = sorted(f"{a} / mes_central {m}" for x, (a, m) in desv if x >= 1)
                declarados = sorted(
                    ae["verificacion"]["por_magnitud"][k]["trimestres_sobre_una_persona"])
                check(sobre == declarados,
                      f"ajuste estacional · {nombre}: los desvíos sobre una persona son los "
                      f"declarados",
                      f"medidos {_recorta(sobre)} · declarados {_recorta(declarados)}")

            # La identidad `ft = o + do` se cumple en las dos columnas de la planilla, y
            # en la ajustada eso NO es trivial: dice que el INE no desestacionaliza las
            # tres series por separado (ver `identidad` en el archivo). Si una publicación
            # futura cambiara de método, se nota aquí.
            for c, etiq in (("sin_ajustar", "sin ajustar"), ("ajustada", "ajustadas")):
                res = max(abs(d[f"ft_{c}"] - d[f"o_{c}"] - d[f"do_{c}"]) for d in serie)
                check(res <= 1,
                      f"ajuste estacional · identidad ft = o + do en las cifras {etiq}",
                      f"residuo máximo {res} persona(s) sobre {len(serie)} trimestres "
                      f"(1 es el redondeo de tres cifras por separado)")

        # --- desagregación por sexo de la misma planilla (hojas `niveles_h` y `niveles_m`)
        # Las dos hojas tienen la MISMA forma y solo se distinguen por el rótulo de su fila 3,
        # así que el error que hay que cazar es la transcripción cruzada o desplazada. Tres
        # controles lo cazan, y ninguno se apoya en el otro.
        AE_SEXO = {"hombres": 1, "mujeres": 2}
        campos_sx = [f"{k}_{sx}_{c}" for k in AE_MAG for sx in AE_SEXO
                     for c in ("sin_ajustar", "ajustada")]
        faltan_sx = [c for c in campos_sx if any(c not in d for d in serie)]
        check(not faltan_sx,
              "ajuste estacional · las tres magnitudes están por sexo en toda la serie",
              f"{len(campos_sx)} campos × {len(serie)} trimestres"
              + (f" · faltan {_recorta(faltan_sx)}" if faltan_sx else ""))

        if faltan_sx:
            print("  (faltan campos por sexo: se omiten los contrastes por sexo)")
        else:
            # (1) la identidad dentro de cada sexo: una hoja cruzada la rompe de inmediato.
            for sx in AE_SEXO:
                for c, etiq in (("sin_ajustar", "sin ajustar"), ("ajustada", "ajustadas")):
                    res = max(abs(d[f"ft_{sx}_{c}"] - d[f"o_{sx}_{c}"] - d[f"do_{sx}_{c}"])
                              for d in serie)
                    check(res <= 1,
                          f"ajuste estacional · identidad ft = o + do en {sx}, cifras {etiq}",
                          f"residuo máximo {res} persona(s) sobre {len(serie)} trimestres")

            # (2) el cierre `total = hombres + mujeres`. En las columnas sin ajustar es
            # definitorio; en las AJUSTADAS no tenía por qué cumplirse y se cumple exacto, lo
            # que dice que el INE no desestacionaliza por sexo por separado (ver
            # `cierre_por_sexo` en el archivo). Si una publicación futura cambiara de método,
            # se nota aquí y no en una lámina ya publicada.
            for k, nombre in AE_MAG.items():
                for c, etiq in (("sin_ajustar", "sin ajustar"), ("ajustada", "ajustadas")):
                    res = max(abs(d[f"{k}_hombres_{c}"] + d[f"{k}_mujeres_{c}"] - d[f"{k}_{c}"])
                              for d in serie)
                    check(res <= 1,
                          f"ajuste estacional · {nombre} {etiq}: total = hombres + mujeres",
                          f"residuo máximo {res} persona(s) sobre {len(serie)} trimestres "
                          f"(1 es el redondeo de tres cifras por separado)")

            # (3) el ancla externa: las seis columnas sin ajustar contra un recómputo desde los
            # microdatos. La tabla integrada solo trae las ocupadas por sexo, así que la fuerza
            # de trabajo y las desocupadas por sexo únicamente se pueden verificar así.
            micro_sx = sorted(MICRO_DIR.glob("ene-*.parquet"))
            if len(micro_sx) < 12:
                print(f"  (solo {len(micro_sx)} de 12 archivos de microdatos: se omite el "
                      "contraste por sexo contra microdatos)")
            else:
                partes = []
                for p in micro_sx:
                    md = pd.read_parquet(p, columns=["ano_trimestre", "mes_central", "sexo",
                                                     "activ", "fact_cal"])
                    md = md[md.activ.isin([1, 2])]
                    partes.append(md.groupby(["ano_trimestre", "mes_central", "sexo", "activ"],
                                             observed=True).fact_cal.sum().reset_index())
                mg = pd.concat(partes)
                recalc: dict[tuple, dict[str, float]] = {}
                for r in mg.itertuples():
                    cel = recalc.setdefault((int(r.ano_trimestre), int(r.mes_central),
                                             int(r.sexo)), {"o": 0.0, "do": 0.0})
                    cel["o" if r.activ == 1 else "do"] += float(r.fact_cal)
                for cel in recalc.values():
                    cel["ft"] = cel["o"] + cel["do"]

                decl = ae["verificacion"]["por_sexo"]["por_magnitud"]
                sin_par = [(d["ano_trimestre"], d["mes_central"]) for d in serie
                           for cod in AE_SEXO.values()
                           if (d["ano_trimestre"], d["mes_central"], cod) not in recalc]
                check(not sin_par,
                      "ajuste estacional · todo trimestre de la serie tiene recómputo de "
                      "microdatos para los dos sexos",
                      f"{len(serie)} trimestres × 2 sexos"
                      + (f" · sin pareja {_recorta(sin_par)}" if sin_par else ""))
                for sx, cod in AE_SEXO.items():
                    for k, nombre in AE_MAG.items():
                        desv = [(abs(d[f"{k}_{sx}_sin_ajustar"]
                                     - recalc[(d["ano_trimestre"], d["mes_central"], cod)][k]),
                                 (d["ano_trimestre"], d["mes_central"])) for d in serie
                                if (d["ano_trimestre"], d["mes_central"], cod) in recalc]
                        if not desv:
                            continue
                        peor = max(x for x, _ in desv)
                        check(peor <= TOL_PLANILLA,
                              f"ajuste estacional · {nombre} de {sx} sin ajustar reproduce los "
                              f"microdatos",
                              f"{len(desv)} trimestres, peor desvío {peor:.2f} personas")
                        # Igual que en el total: el desvío que supera una persona está
                        # declarado trimestre por trimestre, y la tolerancia no lo tapa.
                        sobre = sorted(f"{a} / mes_central {m}" for x, (a, m) in desv if x >= 1)
                        declarados = sorted(decl[sx][k]["trimestres_sobre_una_persona"])
                        check(sobre == declarados,
                              f"ajuste estacional · {nombre} de {sx}: los desvíos sobre una "
                              f"persona son los declarados",
                              f"medidos {_recorta(sobre)} · declarados {_recorta(declarados)}")

        ultimo = serie[-1]
        check((ultimo["ano_trimestre"], ultimo["mes_central"]) == (ano, mes),
              "ajuste estacional · la serie llega al release vigente",
              f"serie termina en {ultimo['ano_trimestre']}-{ultimo['mes_central']:02d}, "
              f"release {ano}-{mes:02d} (hay que retranscribir la planilla COMPLETA)")

    # ---------------------------------------------------------------- fin
    print(f"\n{'—' * 56}")
    if fallos:
        print(f"✗ {len(fallos)} de {checks} verificaciones FALLARON:")
        for x in fallos:
            print(f"    · {x}")
        return 1
    print(f"✓ {checks}/{checks} verificaciones OK — la base es consistente "
          "internamente, con los microdatos y con los boletines del INE.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
