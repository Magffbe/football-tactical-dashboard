import time
import pandas as pd
import ScraperFC as sfc
from sqlalchemy import text
from database.connection import engine

LIGAS_EUROPA = [
    "Spain La Liga",
    "England Premier League",
    "UEFA Champions League",
    "Italy Serie A",
    "Germany Bundesliga",
    "France Ligue 1",
]

# Cada temporada apunta a las competiciones que usan ese formato de calendario.
COMPETENCIAS_POR_TEMPORADA: dict[str, list[str]] = {
    "2026-2027": LIGAS_EUROPA,
    "2026": ["USA MLS"],
}


def limpiar_columnas_sql(df: pd.DataFrame) -> pd.DataFrame:
    """Aplana columnas de FBref, quita columnas residuales y estandariza a snake_case."""
    nuevas_cols = []
    for col in df.columns:
        if isinstance(col, tuple):
            n0, n1 = col[0], col[1]
            if "Per 90" in n0:
                nuevas_cols.append(f"{n1}_P90")
            elif "Performance" in n0:
                nuevas_cols.append(f"{n1}_Total")
            else:
                nuevas_cols.append(n1)
        else:
            nuevas_cols.append(col)

    df.columns = nuevas_cols

    if "Player" in df.columns:
        df = df[df["Player"] != "Player"].copy()

    df = df.loc[:, ~df.columns.str.contains("^Unnamed", case=False, na=False)]

    df.columns = (
        df.columns.astype(str)
        .str.strip()
        .str.lower()
        .str.replace(" ", "_", regex=False)
        .str.replace("-", "_", regex=False)
        .str.replace("%", "pct", regex=False)
        .str.replace("/", "_per_", regex=False)
    )

    df = df.loc[:, df.columns != ""]
    df = df.loc[:, ~df.columns.duplicated()]
    return df


def preparar_tipos(df: pd.DataFrame) -> pd.DataFrame:
    """Convierte columnas clave a numéricas para mantener consistencia en PostgreSQL."""
    if "age" in df.columns:
        df["age"] = df["age"].astype(str).str.split("-").str[0]

    cols_numericas = [
        "age", "born", "mp", "starts", "min", "90s",
        "gls_total", "ast_total", "g+a_total",
        "g_pk_total", "pk_total", "pkatt_total",
        "crdy_total", "crdr_total",
        "gls_p90", "ast_p90", "g+a_p90", "g_pk_p90", "g+a_pk_p90",
        "matches",
    ]
    for col in cols_numericas:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def guardar_liga_en_supabase(df_liga: pd.DataFrame, temp: str, liga: str, cols_db: list[str]):
    """Reemplaza únicamente los registros de esa temporada y esa liga."""
    df_prep = df_liga.copy()
    for c in cols_db:
        if c not in df_prep.columns:
            df_prep[c] = None
    df_prep = df_prep[cols_db]

    df_limpio_db = df_prep.astype(object).where(pd.notna(df_prep), None)
    filas_df = df_limpio_db.to_dict(orient="records")

    cols_sql = ", ".join([f'"{c}"' for c in cols_db])
    param_names = [f"p_{idx}" for idx in range(len(cols_db))]
    vals_sql = ", ".join([f":{p}" for p in param_names])

    registros = [
        {param_names[idx]: fila.get(c) for idx, c in enumerate(cols_db)}
        for fila in filas_df
    ]

    with engine.connect() as conn:
        conn.execute(
            text("DELETE FROM estadisticas_fbref WHERE temporada = :temp AND liga = :liga"),
            {"temp": temp, "liga": liga},
        )
        tamano_lote = 50
        for i in range(0, len(registros), tamano_lote):
            lote = registros[i : i + tamano_lote]
            conn.execute(
                text(f"INSERT INTO estadisticas_fbref ({cols_sql}) VALUES ({vals_sql})"),
                lote,
            )
        conn.commit()


def actualizar_supabase(solo_temporadas: list[str] | None = None):
    print("Iniciando actualizar_supabase...")
    scraper = sfc.FBref()

    with engine.connect() as conn:
        cols_db = pd.read_sql(
            text("SELECT * FROM estadisticas_fbref LIMIT 1"), conn
        ).columns.tolist()

    items = COMPETENCIAS_POR_TEMPORADA.items()
    if solo_temporadas is not None:
        permitidas = set(solo_temporadas)
        items = [(t, l) for t, l in items if t in permitidas]

    for temp, ligas_temp in items:
        actualizadas = 0
        print(f"\n================ TEMPORADA {temp} ================")

        for idx, liga in enumerate(ligas_temp):
            try:
                print(f"⏳ Descargando {liga} ({temp}) desde FBref...")
                datos_dict = scraper.scrape_stats(temp, liga, "standard")
                df_raw = datos_dict["player"].copy()

                df = limpiar_columnas_sql(df_raw)
                df["liga"] = liga
                df["temporada"] = temp
                df = preparar_tipos(df)

                if df.empty:
                    print(f"⚠️ {liga} ({temp}) devolvió 0 filas; se omite guardado.")
                else:
                    print(f"🔄 Actualizando {liga} ({temp}) en Supabase ({len(df)} filas)...")
                    guardar_liga_en_supabase(df, temp, liga, cols_db)
                    actualizadas += 1
                    print(f"✅ {liga} actualizada con éxito.")
            except Exception as e:
                print(f"⚠️ Error en {liga} ({temp}): {e}")

            if idx < len(ligas_temp) - 1:
                time.sleep(8)

        if actualizadas > 0:
            print(f"\n🎉 Temporada '{temp}': {actualizadas}/{len(ligas_temp)} ligas actualizadas en Supabase.")
        else:
            print(f"\n❌ No se pudo actualizar ninguna liga para la temporada {temp}.")


if __name__ == "__main__":
    # Para cargar solo MLS hoy sin re-descargar Europa:
    # cambia la línea de abajo a actualizar_supabase(solo_temporadas=["2026"])
    actualizar_supabase(solo_temporadas=["2026"])