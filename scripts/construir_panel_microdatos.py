#!/usr/bin/env python3
"""
construir_panel_encuestados.py
================================
Lee los CSV raw publicados por el INE y los agrupa por trimestre móvil
(con mes central), creando un archivo Parquet con microdatos por trimestre.

Cada archivo se guarda en data/processed/microdatos/ene-<MM>-<sufijo>.parquet
"""

import warnings
# Silenciar el único FutureWarning ruidoso
warnings.filterwarnings(
    "ignore",
    message="The behavior of DataFrame concatenation with empty or all-NA entries is deprecated",
    category=FutureWarning,
)

import pathlib
import pandas as pd
import yaml
import sys

# Rutas
BASE_DIR       = pathlib.Path(__file__).resolve().parents[1]
RAW            = BASE_DIR / "data" / "raw" / "ine"
PROCESSED      = BASE_DIR / "data" / "processed"
MICRODATA_DIR  = PROCESSED / "microdatos"
CONFIG_PATH    = BASE_DIR / "config" / "columns.yml"

# Definición de columnas a leer (subset_columns) y orden en el YAML
CFG = yaml.safe_load(open(CONFIG_PATH, encoding="utf-8"))

# Desde el trimestre AMJ 2026 (adopción CISO-18) el INE renombró columnas en
# los CSV publicados; se normalizan a los nombres históricos del pipeline.
# id = "Iniciador/a disponible" → publicado como idisp desde AMJ 2026.
RENAMES = {"idisp": "id"}

# Desde SON 2026 el INE mide la informalidad con las directrices de la CIET 21 (2023):
# retiró `ocup_form` y `sector` y publica cuatro variantes de la primera y dos de la segunda.
# Las oficiales del boletín son `ocup_form_ciso` y `sector_ciso` (boletín 338: 22,6 % y
# 16,3 %, reproducidos al individuo). El pipeline conserva sus nombres históricos y los
# llena desde la variante oficial SOLO cuando el crudo no trae la variable antigua.
# El INE republicó con estas variables todas las bases desde JAS 2017: cuando esos crudos
# se vuelvan a descargar, la serie completa queda en la definición nueva sin tocar código.
ALTERNATIVAS = {"ocup_form": "ocup_form_ciso", "sector": "sector_ciso"}
# `ocup_form_def` dice, fila a fila, con qué definición se midió la formalidad. Las dos NO
# son comparables: toda comparación entre períodos debe exigir que coincida.
DEF_PREVIA, DEF_CIET21 = "previa", "ciet21"

def trimester_code(filename: str) -> str:
    """
    Dada una filename tipo 'ene-2025-02-efm.csv', devuelve '02-efm'
    """
    parts = filename.split("-")[2:4]
    return "-".join(parts).split(".")[0]

def preprocess(df: pd.DataFrame) -> pd.DataFrame:
    """
    Normaliza fact_cal: reemplaza coma por punto y a float.
    """
    if "fact_cal" in df.columns:
        df["fact_cal"] = (
            df["fact_cal"]
              .astype(str)
              .str.replace(",", ".", regex=False)
              .astype(float)
        )
    return df

def normalizar_formalidad(df: pd.DataFrame) -> pd.DataFrame:
    """Llena `ocup_form` y `sector` desde las variantes CIET 21 si faltan, y marca la definición."""
    if "ocup_form" in df.columns:
        definicion = DEF_PREVIA
    elif ALTERNATIVAS["ocup_form"] in df.columns:
        df["ocup_form"] = df[ALTERNATIVAS["ocup_form"]]
        definicion = DEF_CIET21
    else:
        definicion = None            # antes de JAS 2017 la ENE no mide formalidad
    if "sector" not in df.columns and ALTERNATIVAS["sector"] in df.columns:
        df["sector"] = df[ALTERNATIVAS["sector"]]
    df["ocup_form_def"] = pd.Series(definicion if definicion else pd.NA,
                                    index=df.index, dtype="string")
    return df


def main() -> None:
    # `--solo 10-son` reconstruye un único trimestre móvil (el del release) sin releer
    # los demás crudos ni reescribir sus Parquet.
    solo = sys.argv[sys.argv.index("--solo") + 1] if "--solo" in sys.argv else None
    # Crear carpeta de microdatos si no existe
    MICRODATA_DIR.mkdir(parents=True, exist_ok=True)

    # Agrupar DataFrames por código de trimestre
    buckets: dict[str, list[pd.DataFrame]] = {}

    for csv_path in RAW.glob("*.csv"):
        tri = trimester_code(csv_path.name)
        if solo and tri != solo:
            continue
        # Leer solo columnas que existan
        df = pd.read_csv(
            csv_path,
            sep=";",
            encoding="latin-1",
            low_memory=False,
            usecols=lambda c: c in CFG["subset_columns"] or c in RENAMES
        )
        # Normalizar nombres nuevos del INE a los históricos (sin pisar existentes)
        df = df.rename(columns={k: v for k, v in RENAMES.items() if v not in df.columns})
        df = normalizar_formalidad(df)
        # Asegurar que todas las columnas del YAML estén presentes
        missing = set(CFG["subset_columns"]) - set(df.columns)
        for col in missing:
            df[col] = pd.Series(pd.NA, index=df.index, dtype="string")
        # Reordenar
        df = df.reindex(columns=CFG["subset_columns"])
        # Preprocesar fact_cal
        df = preprocess(df)
        # Acumular en bucket
        buckets.setdefault(tri, []).append(df)

    # Concatenar y guardar un Parquet por cada trimestre móvil
    for tri, frames in buckets.items():
        out = pd.concat(frames, ignore_index=True)
        output_path = MICRODATA_DIR / f"ene-{tri}.parquet"
        out.to_parquet(output_path, index=False, engine="pyarrow")
        print(f"✔ Guardado microdatos: {output_path.relative_to(PROCESSED)}  ({len(out):,} filas)")

if __name__ == "__main__":
    sys.exit(main())
