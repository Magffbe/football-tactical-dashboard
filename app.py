import numpy as np
import streamlit as st
import pandas as pd
import matplotlib.pyplot as plt
from sqlalchemy import text
from database.connection import engine


# ---------------------------------------------------------
# 1. CONFIGURACIÓN GENERAL Y ESTILOS RESPONSIVE
# ---------------------------------------------------------
st.set_page_config(
    page_title="Football Scouting Analytics | Europa & MLS",
    page_icon="⚽",
    layout="wide",
)

st.markdown(
    """
    <style>
        .block-container {
            padding-top: 1.5rem;
            padding-bottom: 2rem;
            max-width: 1400px;
        }
        div[data-testid="stMetric"] {
            background-color: rgba(25, 35, 45, 0.55);
            border: 1px solid rgba(148, 163, 184, 0.2);
            padding: 0.75rem 0.9rem;
            border-radius: 0.6rem;
        }
        div[data-testid="stMetricValue"] {
            font-size: clamp(1.15rem, 1.8vw, 1.65rem);
        }
        @media (max-width: 768px) {
            .block-container {
                padding-left: 0.85rem;
                padding-right: 0.85rem;
            }
        }
    </style>
    """,
    unsafe_allow_html=True,
)

st.title("⚽ Plataforma de Scouting — Europa & MLS")
st.caption(
    "Evaluación de perfiles en competiciones europeas y MLS: cruce entre volumen (_total), eficiencia (_p90), minutos y edad."
)

TEMPORADAS_POR_LIGA: dict[str, list[str]] = {
    "Spain La Liga": ["2026-2027", "2025-2026"],
    "England Premier League": ["2026-2027", "2025-2026"],
    "UEFA Champions League": ["2026-2027", "2025-2026"],
    "Italy Serie A": ["2026-2027", "2025-2026"],
    "Germany Bundesliga": ["2026-2027", "2025-2026"],
    "France Ligue 1": ["2026-2027", "2025-2026"],
    "USA MLS": ["2026"],
}


@st.cache_data(ttl=600, show_spinner=False)
def cargar_datos_fbref(temporada: str, liga: str) -> pd.DataFrame:
    query = text(
        """
        SELECT *
        FROM estadisticas_fbref
        WHERE temporada = :temporada
          AND liga = :liga
        """
    )
    with engine.connect() as conn:
        df_limpio = pd.read_sql(query, conn, params={"temporada": temporada, "liga": liga})

    cols_numericas = [
        "age", "mp", "starts", "min", "90s",
        "gls_total", "ast_total", "g+a_total", "g_pk_total", "pk_total",
        "crdy_total", "crdr_total",
        "gls_p90", "ast_p90", "g+a_p90", "g_pk_p90",
    ]
    for c in cols_numericas:
        if c in df_limpio.columns:
            df_limpio[c] = pd.to_numeric(df_limpio[c], errors="coerce").fillna(0)

    if "g+a_total" not in df_limpio.columns and {"gls_total", "ast_total"}.issubset(df_limpio.columns):
        df_limpio["g+a_total"] = df_limpio["gls_total"] + df_limpio["ast_total"]

    if "g+a_p90" not in df_limpio.columns and {"gls_p90", "ast_p90"}.issubset(df_limpio.columns):
        df_limpio["g+a_p90"] = df_limpio["gls_p90"] + df_limpio["ast_p90"]

    return df_limpio


def clasificar_perfil(row, prom_vol: float, prom_efi: float) -> str:
    vol = row.get("g+a_total", 0)
    efi = row.get("g+a_p90", 0)
    if vol >= prom_vol and efi >= prom_efi:
        return "Alto Volumen + Alta Eficiencia"
    if vol < prom_vol and efi >= prom_efi:
        return "Eficiencia en Muestra Menor"
    if vol >= prom_vol and efi < prom_efi:
        return "Volumen / Acumulación"
    return "Base / Desarrollo"


def auditar_muestra(df_base: pd.DataFrame, df_activo: pd.DataFrame) -> dict:
    total_base = len(df_base)
    total_activo = len(df_activo)
    retencion_pct = (total_activo / total_base * 100) if total_base else 0.0

    jugadores_unicos = (
        int(df_activo["player"].nunique()) if "player" in df_activo.columns else 0
    )
    edad_cero = (
        int((df_activo["age"] <= 0).sum()) if "age" in df_activo.columns else 0
    )
    min_cero_base = (
        int((df_base["min"] <= 0).sum()) if "min" in df_base.columns else 0
    )

    duplicados_activo = 0
    if {"player", "squad"}.issubset(df_activo.columns) and not df_activo.empty:
        duplicados_activo = int(
            df_activo.duplicated(subset=["player", "squad"], keep=False).sum()
        )

    return {
        "total_base": total_base,
        "total_activo": total_activo,
        "retencion_pct": retencion_pct,
        "jugadores_unicos": jugadores_unicos,
        "edad_cero": edad_cero,
        "min_cero_base": min_cero_base,
        "duplicados_activo": duplicados_activo,
    }


def calcular_priorizacion_hibrida(
    df: pd.DataFrame,
    k_minutos: float = 900.0,
    w_efi: float = 0.45,
    w_vol: float = 0.25,
    w_min: float = 0.15,
    w_edad: float = 0.15,
    objetivo_sub23: bool = True,
) -> pd.DataFrame:
    out = df.copy()
    mins = out["min"].clip(lower=0).astype(float)
    efi_raw = out["g+a_p90"].astype(float)
    vol_raw = out["g+a_total"].astype(float)

    # Media ponderada por minutos como prior de la muestra (con fallback a media simple)
    total_mins = float(mins.sum())
    prior_efi = float((efi_raw * mins).sum() / total_mins) if total_mins > 0 else float(efi_raw.mean())

    # Contracción empírica (shrinkage) hacia la media por minutos jugados
    peso_shrink = mins / (mins + max(k_minutos, 1.0))
    out["g+a_p90_adj"] = peso_shrink * efi_raw + (1.0 - peso_shrink) * prior_efi

    # Percentiles (0-100)
    out["pct_efi_adj"] = out["g+a_p90_adj"].rank(pct=True) * 100.0
    out["pct_vol"] = vol_raw.rank(pct=True) * 100.0
    out["pct_min"] = mins.rank(pct=True) * 100.0

    # Factor edad (si age <= 0 se neutraliza en 50)
    edades = out["age"].astype(float)
    if objetivo_sub23:
        factor_edad = np.where(
            edades <= 0,
            50.0,
            np.clip(100.0 - np.maximum(0.0, edades - 21.0) * 6.0, 15.0, 100.0),
        )
    else:
        factor_edad = np.where(
            edades <= 0,
            50.0,
            100.0 - np.abs(edades - 26.0) * 4.5,
        )
        factor_edad = np.clip(factor_edad, 20.0, 100.0)
    out["pct_edad"] = factor_edad

    suma_pesos = max(w_efi + w_vol + w_min + w_edad, 1e-6)
    wn_efi, wn_vol, wn_min, wn_edad = (
        w_efi / suma_pesos,
        w_vol / suma_pesos,
        w_min / suma_pesos,
        w_edad / suma_pesos,
    )

    out["score_prioridad"] = (
        wn_efi * out["pct_efi_adj"]
        + wn_vol * out["pct_vol"]
        + wn_min * out["pct_min"]
        + wn_edad * out["pct_edad"]
    )

    # Z-score compuesto -> probabilidad logística calibrada de sostener rendimiento sobre la media
    media_efi = float(out["g+a_p90_adj"].mean())
    std_efi = float(out["g+a_p90_adj"].std(ddof=0)) or 1.0
    media_vol = float(vol_raw.mean())
    std_vol = float(vol_raw.std(ddof=0)) or 1.0

    z_efi = (out["g+a_p90_adj"] - media_efi) / std_efi
    z_vol = (vol_raw - media_vol) / std_vol
    z_conf = np.sqrt(peso_shrink) - 0.5
    logit = 0.85 * z_efi + 0.45 * z_vol + 0.65 * z_conf
    out["prob_rendimiento_pct"] = (1.0 / (1.0 + np.exp(-logit))) * 100.0

    return out.sort_values(by=["score_prioridad", "prob_rendimiento_pct"], ascending=False)


@st.cache_data(ttl=120, show_spinner=False)
def cargar_notas_scouting(jugador: str | None = None) -> pd.DataFrame:
    if jugador:
        query = text(
            """
            SELECT id, jugador, equipo, liga, temporada, etiqueta, nota, creado_en
            FROM notas_scouting
            WHERE jugador = :jugador
            ORDER BY creado_en DESC, id DESC
            """
        )
        with engine.connect() as conn:
            return pd.read_sql(query, conn, params={"jugador": jugador})

    query = text(
        """
        SELECT id, jugador, equipo, liga, temporada, etiqueta, nota, creado_en
        FROM notas_scouting
        ORDER BY creado_en DESC, id DESC
        """
    )
    with engine.connect() as conn:
        return pd.read_sql(query, conn)


def guardar_nota_scouting(
    jugador: str,
    equipo: str,
    liga: str,
    temporada: str,
    etiqueta: str,
    nota: str,
) -> None:
    insert_query = text(
        """
        INSERT INTO notas_scouting (jugador, equipo, liga, temporada, etiqueta, nota)
        VALUES (:jugador, :equipo, :liga, :temporada, :etiqueta, :nota)
        """
    )
    with engine.begin() as conn:
        conn.execute(
            insert_query,
            {
                "jugador": jugador,
                "equipo": equipo,
                "liga": liga,
                "temporada": temporada,
                "etiqueta": etiqueta,
                "nota": nota.strip(),
            },
        )
    cargar_notas_scouting.clear()


def eliminar_nota_scouting(nota_id: int) -> None:
    delete_query = text("DELETE FROM notas_scouting WHERE id = :nota_id")
    with engine.begin() as conn:
        conn.execute(delete_query, {"nota_id": int(nota_id)})
    cargar_notas_scouting.clear()


@st.cache_data(ttl=120, show_spinner=False)
def cargar_shortlist_scouting() -> pd.DataFrame:
    query = text(
        """
        SELECT id, jugador, equipo, liga, temporada, pos, age, min,
               g_a_total, g_a_p90, prioridad, motivo, creado_en
        FROM shortlist_scouting
        ORDER BY
            CASE prioridad
                WHEN 'Alta' THEN 1
                WHEN 'Media' THEN 2
                ELSE 3
            END,
            creado_en DESC, id DESC
        """
    )
    with engine.connect() as conn:
        return pd.read_sql(query, conn)


def guardar_en_shortlist(
    jugador: str,
    equipo: str,
    liga: str,
    temporada: str,
    pos: str,
    age: int,
    min_jugados: int,
    g_a_total: float,
    g_a_p90: float,
    prioridad: str,
    motivo: str,
) -> None:
    query = text(
        """
        INSERT INTO shortlist_scouting (
            jugador, equipo, liga, temporada, pos, age, min,
            g_a_total, g_a_p90, prioridad, motivo
        )
        VALUES (
            :jugador, :equipo, :liga, :temporada, :pos, :age, :min,
            :g_a_total, :g_a_p90, :prioridad, :motivo
        )
        ON CONFLICT (jugador, liga, temporada)
        DO UPDATE SET
            equipo = EXCLUDED.equipo,
            pos = EXCLUDED.pos,
            age = EXCLUDED.age,
            min = EXCLUDED.min,
            g_a_total = EXCLUDED.g_a_total,
            g_a_p90 = EXCLUDED.g_a_p90,
            prioridad = EXCLUDED.prioridad,
            motivo = EXCLUDED.motivo
        """
    )
    with engine.begin() as conn:
        conn.execute(
            query,
            {
                "jugador": jugador,
                "equipo": equipo,
                "liga": liga,
                "temporada": temporada,
                "pos": pos,
                "age": int(age),
                "min": int(min_jugados),
                "g_a_total": float(g_a_total),
                "g_a_p90": float(g_a_p90),
                "prioridad": prioridad,
                "motivo": motivo.strip(),
            },
        )
    cargar_shortlist_scouting.clear()


def eliminar_de_shortlist(shortlist_id: int) -> None:
    query = text("DELETE FROM shortlist_scouting WHERE id = :shortlist_id")
    with engine.begin() as conn:
        conn.execute(query, {"shortlist_id": int(shortlist_id)})
    cargar_shortlist_scouting.clear()


# ---------------------------------------------------------
# 2. FILTROS PRINCIPALES DE SCOUTING
# ---------------------------------------------------------
col_f1, col_f2, col_f3 = st.columns([2.2, 1.5, 1.3])
with col_f1:
    liga_sel = st.selectbox(
        "Competición",
        list(TEMPORADAS_POR_LIGA.keys()),
        key="p4_liga",
    )
temporadas_disp = TEMPORADAS_POR_LIGA.get(liga_sel, ["2026-2027"])
with col_f2:
    temporada_sel = st.selectbox(
        "Temporada",
        temporadas_disp,
        index=0,
        key=f"p4_temp_{liga_sel}",
    )
with col_f3:
    min_minutos = st.number_input(
        "Mín. Minutos",
        min_value=0,
        max_value=3600,
        value=450,
        step=90,
        key="p4_mins",
    )

if liga_sel == "USA MLS":
    st.caption("Contexto de calendario: USA MLS utiliza corte anual (temporada 2026). Compara medianas dentro de la liga, no contra Europa.")
else:
    st.caption("Contexto de calendario: competición europea en formato partido (temporadas 2026-2027 / 2025-2026).")

try:
    with st.spinner(f"Consultando {liga_sel} ({temporada_sel})..."):
        df_liga = cargar_datos_fbref(temporada_sel, liga_sel)

    if df_liga.empty:
        st.warning("No hay registros en la base para esta combinación de competición y temporada.")
        st.stop()

    col_sub1, col_sub2, col_sub3, col_sub4 = st.columns([1.6, 1.4, 1.5, 1.5])
    with col_sub1:
        equipos_disp = ["Todos los equipos"] + sorted(df_liga["squad"].dropna().unique().tolist())
        equipo_filtro = st.selectbox("Club", equipos_disp, key="p4_club")
    with col_sub2:
        posiciones_disp = ["Todas las posiciones"] + sorted(df_liga["pos"].dropna().unique().tolist())
        pos_filtro = st.selectbox("Posición", posiciones_disp, key="p4_pos")
    with col_sub3:
        edades_validas = df_liga.loc[df_liga["age"] > 0, "age"]
        edad_min_abs = int(edades_validas.min()) if not edades_validas.empty else 16
        edad_max_abs = int(edades_validas.max()) if not edades_validas.empty else 40
        if edad_min_abs < edad_max_abs:
            rango_edad = st.slider(
                "Rango de Edad",
                min_value=edad_min_abs,
                max_value=edad_max_abs,
                value=(edad_min_abs, edad_max_abs),
                key="p4_edad",
            )
        else:
            rango_edad = (edad_min_abs, edad_max_abs)
            st.caption(f"Edad disponible: {edad_min_abs}")
    with col_sub4:
        buscar_jugador = st.text_input(
            "Buscar Jugador",
            placeholder="Ej. Yamal, Raphinha...",
            key="p4_buscar",
        ).strip()

    df_filtrado = df_liga[df_liga["min"] >= min_minutos].copy()
    if equipo_filtro != "Todos los equipos":
        df_filtrado = df_filtrado[df_filtrado["squad"] == equipo_filtro]
    if pos_filtro != "Todas las posiciones":
        df_filtrado = df_filtrado[df_filtrado["pos"] == pos_filtro]
    if "age" in df_filtrado.columns and not df_filtrado.empty:
        df_filtrado = df_filtrado[
            ((df_filtrado["age"] >= rango_edad[0]) & (df_filtrado["age"] <= rango_edad[1]))
            | (df_filtrado["age"] == 0)
        ]
    if buscar_jugador and "player" in df_filtrado.columns:
        df_filtrado = df_filtrado[df_filtrado["player"].str.contains(buscar_jugador, case=False, na=False)]

    if df_filtrado.empty:
        st.warning(
            "Ningún jugador cumple con todos los filtros actuales. "
            "Prueba bajar el mínimo de minutos o ampliar edad/posición."
        )
        st.stop()

    prom_vol = float(df_filtrado["g+a_total"].mean()) if "g+a_total" in df_filtrado.columns else 0.0
    prom_efi = float(df_filtrado["g+a_p90"].mean()) if "g+a_p90" in df_filtrado.columns else 0.0
    df_filtrado["perfil_scouting"] = df_filtrado.apply(
        lambda r: clasificar_perfil(r, prom_vol, prom_efi), axis=1
    )

    # ---------------------------------------------------------
    # 3. KPIs CLAVE DEL FILTRO ACTIVO
    # ---------------------------------------------------------
    top_vol = df_filtrado.sort_values(by="g+a_total", ascending=False).iloc[0]
    top_efi = df_filtrado.sort_values(by="g+a_p90", ascending=False).iloc[0]
    top_gol = df_filtrado.sort_values(by="gls_total", ascending=False).iloc[0]

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("👥 Jugadores en Muestra", f"{len(df_filtrado)}", f"Mín. {min_minutos} min")
    k2.metric("🔥 Líder en Volumen (G+A)", f"{top_vol['player']} ({int(top_vol['g+a_total'])})", top_vol.get("squad", ""))
    k3.metric("⚡ Mayor Eficiencia G+A/90", f"{top_efi['player']} ({top_efi['g+a_p90']:.2f})", top_efi.get("squad", ""))
    k4.metric("⚽ Máximo Goleador", f"{top_gol['player']} ({int(top_gol['gls_total'])})", top_gol.get("squad", ""))

    audit = auditar_muestra(df_liga, df_filtrado)
    if audit["total_activo"] < 15:
        st.warning(
            f"⚠️ Muestra pequeña ({audit['total_activo']} registros): las medianas del cuadrante "
            "pueden ser sensibles a valores atípicos."
        )

    with st.expander("🩺 Calidad de muestra y esquema", expanded=False):
        a1, a2, a3, a4 = st.columns(4)
        a1.metric(
            "Retención de filtros",
            f"{audit['retencion_pct']:.1f}%",
            f"{audit['total_activo']} / {audit['total_base']} filas",
        )
        a2.metric("Jugadores únicos", f"{audit['jugadores_unicos']}", "En muestra activa")
        a3.metric("Edad = 0 / Nula", f"{audit['edad_cero']}", "Revisar ficha si > 0")
        a4.metric(
            "Duplicados (player, squad)",
            f"{audit['duplicados_activo']}",
            f"Base min<=0: {audit['min_cero_base']}",
        )
        st.caption(
            "Índice SQL activo: `idx_estadisticas_fbref_liga_temp` en `(liga, temporada)`. "
            "Si `jugadores_unicos` es menor que las filas en una liga, revisa transferencias multi-club."
        )

    st.divider()

    # ---------------------------------------------------------
    # 4. PESTAÑAS ANALÍTICAS PARA SCOUTING Y ANÁLISIS
    # ---------------------------------------------------------
    tab_mapa, tab_def, tab_comp, tab_prio, tab_notas = st.tabs(
        [
            "📈 Volumen vs. Eficiencia",
            "🛡️ Minutos y Rol Defensivo",
            "⚔️ Ranking y Comparador",
            "🎯 Priorización y Percentiles",
            "📝 Nota de Scouting",
        ]
    )

    with tab_mapa:
        col_m1, col_m2 = st.columns([1.6, 1.4])
        with col_m1:
            metrica_efi_x = st.selectbox(
                "Métrica de Eficiencia (Eje X):",
                [c for c in ["g+a_p90", "gls_p90", "ast_p90", "g_pk_p90"] if c in df_filtrado.columns],
                key="p4_efi_x",
            )
        with col_m2:
            metrica_vol_y = st.selectbox(
                "Métrica de Volumen (Eje Y):",
                [c for c in ["g+a_total", "gls_total", "ast_total", "min"] if c in df_filtrado.columns],
                key="p4_vol_y",
            )

        jugadores_ordenados = df_filtrado.sort_values(
            by=[metrica_vol_y, metrica_efi_x], ascending=False
        )["player"].dropna().unique().tolist()

        etiquetas_sel = st.multiselect(
            "Jugadores a etiquetar en el gráfico (hasta 6 para evitar choques):",
            jugadores_ordenados,
            default=jugadores_ordenados[: min(5, len(jugadores_ordenados))],
            max_selections=6,
            key="p4_etiquetas_sel",
        )

        med_x = float(df_filtrado[metrica_efi_x].median())
        med_y = float(df_filtrado[metrica_vol_y].median())

        fig_scat, ax_scat = plt.subplots(figsize=(9.5, 4.6), facecolor="#111827")
        ax_scat.set_facecolor("#111827")

        tamanos = (df_filtrado["min"].clip(lower=90) / 18).tolist()
        ax_scat.scatter(
            df_filtrado[metrica_efi_x],
            df_filtrado[metrica_vol_y],
            s=tamanos,
            color="#22c55e",
            alpha=0.72,
            edgecolors="#f8fafc",
            linewidth=0.8,
        )

        ax_scat.axvline(med_x, color="#94a3b8", linestyle="--", linewidth=1, alpha=0.75)
        ax_scat.axhline(med_y, color="#94a3b8", linestyle="--", linewidth=1, alpha=0.75)

        offsets = [(10, 8), (12, -14), (-48, 8), (-48, -14), (10, -2), (-52, -2)]
        destacados = df_filtrado[df_filtrado["player"].isin(etiquetas_sel)]

        for idx_et, (_, r_et) in enumerate(destacados.iterrows()):
            nombre_corto = str(r_et.get("player", "")).split()[-1]
            dx, dy = offsets[idx_et % len(offsets)]
            ax_scat.annotate(
                nombre_corto,
                (r_et[metrica_efi_x], r_et[metrica_vol_y]),
                xytext=(dx, dy),
                textcoords="offset points",
                color="#f8fafc",
                fontsize=8.5,
                fontweight="bold",
                bbox=dict(
                    boxstyle="round,pad=0.18",
                    facecolor="#111827",
                    edgecolor="#475569",
                    linewidth=0.5,
                    alpha=0.85,
                ),
                arrowprops=dict(arrowstyle="-", color="#94a3b8", lw=0.7, shrinkA=0, shrinkB=4),
            )

        ax_scat.set_xlabel(
            f"Eficiencia: {metrica_efi_x} (línea punteada = mediana: {med_x:.2f})",
            color="#e2e8f0",
        )
        ax_scat.set_ylabel(
            f"Volumen: {metrica_vol_y} (línea punteada = mediana: {med_y:.1f})",
            color="#e2e8f0",
        )
        ax_scat.tick_params(colors="#cbd5e1")
        for spine in ax_scat.spines.values():
            spine.set_color("#334155")
        ax_scat.grid(True, linestyle=":", alpha=0.2, color="#94a3b8")
        st.pyplot(fig_scat, width="stretch")

        st.markdown("##### Top 8 de esta muestra (referencia rápida)")
        cols_rapidas = [
            c
            for c in ["player", "squad", "age", "min", metrica_vol_y, metrica_efi_x, "perfil_scouting"]
            if c in df_filtrado.columns
        ]
        st.dataframe(
            df_filtrado.sort_values(by=[metrica_vol_y, metrica_efi_x], ascending=False)[cols_rapidas].head(8),
            width="stretch",
            hide_index=True,
        )

    with tab_def:
        st.markdown("#### Continuidad, Minutos y Titularidades")
        st.caption(
            "Ideal para evaluar defensas, porteros o jugadores de rol sin forzar métricas de gol/asistencia: "
            "revisa minutos reales, titularidades y partidos completos dentro del filtro actual."
        )

        col_d1, col_d2, col_d3 = st.columns([1.4, 1.3, 1.3])
        with col_d1:
            metrica_def = st.selectbox(
                "Ordenar y graficar por:",
                [c for c in ["min", "starts", "90s", "mp"] if c in df_filtrado.columns],
                key="p4_def_metrica",
            )
        with col_d2:
            max_barras = max(5, min(20, len(df_filtrado)))
            default_barras = min(10, len(df_filtrado))
            top_n_def = st.slider(
                "Cantidad de jugadores en barras:",
                min_value=min(5, len(df_filtrado)),
                max_value=max_barras,
                value=max(min(5, len(df_filtrado)), default_barras),
                key="p4_def_top_n",
            )
        with col_d3:
            jugadores_def_disp = df_filtrado["player"].dropna().unique().tolist()
            idx_def = next(
                (i for i, j in enumerate(jugadores_def_disp) if "Gerard" in j),
                0,
            )
            jugador_def_sel = st.selectbox(
                "Destacar jugador:",
                jugadores_def_disp,
                index=idx_def,
                key="p4_def_jug",
            )

        df_def_sorted = df_filtrado.sort_values(by=[metrica_def, "min"], ascending=False).head(top_n_def).copy()
        df_def_plot = df_def_sorted.iloc[::-1]

        fig_def, ax_def = plt.subplots(figsize=(9.5, 4.5), facecolor="#111827")
        ax_def.set_facecolor("#111827")

        colores_barras = [
            "#38bdf8" if str(p) == jugador_def_sel else "#22c55e"
            for p in df_def_plot["player"]
        ]
        etiquetas_y = [
            f"{str(r['player'])} ({str(r.get('pos', '-'))})"
            for _, r in df_def_plot.iterrows()
        ]

        barras = ax_def.barh(
            etiquetas_y,
            df_def_plot[metrica_def],
            color=colores_barras,
            edgecolor="#f8fafc",
            linewidth=0.6,
            alpha=0.88,
        )

        max_val_def = float(df_def_plot[metrica_def].max()) if not df_def_plot.empty else 1.0
        for barra, (_, r_b) in zip(barras, df_def_plot.iterrows()):
            val = r_b[metrica_def]
            texto_val = f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"
            ax_def.text(
                float(val) + (max_val_def * 0.015),
                barra.get_y() + barra.get_height() / 2,
                texto_val,
                va="center",
                ha="left",
                color="#f8fafc",
                fontsize=8.5,
                fontweight="bold",
            )

        ax_def.set_xlabel(f"Métrica de carga: {metrica_def}", color="#e2e8f0")
        ax_def.tick_params(colors="#cbd5e1")
        for spine in ax_def.spines.values():
            spine.set_color("#334155")
        ax_def.grid(True, axis="x", linestyle=":", alpha=0.2, color="#94a3b8")
        st.pyplot(fig_def, width="stretch")

        fila_def = df_filtrado[df_filtrado["player"] == jugador_def_sel].iloc[0]
        mp_val = int(fila_def.get("mp", 0))
        starts_val = int(fila_def.get("starts", 0))
        min_val = int(fila_def.get("min", 0))
        n90_val = float(fila_def.get("90s", 0))

        d1, d2, d3, d4 = st.columns(4)
        d1.metric("Minutos Jugados", f"{min_val}", f"{n90_val:.1f} noventas")
        d2.metric("Titularidades", f"{starts_val} / {mp_val}", f"PJ: {mp_val}")
        d3.metric("Posición / Edad", f"{fila_def.get('pos', '-')}", f"{int(fila_def.get('age', 0))} años")
        d4.metric(
            "Club",
            f"{fila_def.get('squad', '-')}",
            f"TA: {int(fila_def.get('crdy_total', 0))} | TR: {int(fila_def.get('crdr_total', 0))}",
        )

        st.markdown("##### Tabla de Carga y Rol (muestra filtrada)")
        cols_def = [
            c
            for c in [
                "player", "squad", "pos", "age", "mp", "starts", "min", "90s",
                "crdy_total", "crdr_total", "perfil_scouting",
            ]
            if c in df_filtrado.columns
        ]
        st.dataframe(
            df_filtrado.sort_values(by=[metrica_def, "min"], ascending=False)[cols_def],
            width="stretch",
            hide_index=True,
        )

    with tab_comp:
        cols_mostrar = [
            "player", "squad", "pos", "age", "min",
            "gls_total", "ast_total", "g+a_total",
            "gls_p90", "ast_p90", "g+a_p90", "perfil_scouting",
        ]
        cols_existentes = [c for c in cols_mostrar if c in df_filtrado.columns]
        orden_col = st.selectbox(
            "Ordenar tabla por:",
            [c for c in ["g+a_total", "g+a_p90", "gls_total", "gls_p90", "ast_total", "min", "age"] if c in df_filtrado.columns],
            key="p4_orden",
        )
        df_tabla = df_filtrado.sort_values(by=orden_col, ascending=False)[cols_existentes]
        st.dataframe(df_tabla, width="stretch", hide_index=True)

        st.markdown("#### Comparación Directa (2 a 4 jugadores)")
        jugadores_disp = df_filtrado["player"].dropna().unique().tolist()
        seleccion_comp = st.multiselect(
            "Elige jugadores para comparar:",
            jugadores_disp,
            default=jugadores_disp[: min(3, len(jugadores_disp))],
            max_selections=4,
            key="p4_comp_sel",
        )
        if seleccion_comp:
            cols_comp = [
                c
                for c in ["player", "squad", "pos", "age", "min", "g+a_total", "gls_total", "ast_total", "g+a_p90", "gls_p90", "ast_p90"]
                if c in df_filtrado.columns
            ]
            df_comp = df_filtrado[df_filtrado["player"].isin(seleccion_comp)][cols_comp]
            st.dataframe(df_comp, width="stretch", hide_index=True)

        st.divider()
        st.markdown("#### 📌 Shortlist de Scouting (Persistente)")

        candidatos_shortlist = seleccion_comp if seleccion_comp else jugadores_disp[:1]
        col_s1, col_s2, col_s3 = st.columns([1.4, 2.6, 1.3])
        with col_s1:
            prioridad_sl = st.selectbox(
                "Prioridad:",
                ["Alta", "Media", "Seguimiento"],
                key="p4_sl_prioridad",
            )
        with col_s2:
            motivo_sl = st.text_input(
                "Motivo breve (opcional):",
                placeholder="Ej. Perfil Sub-23 para revisar en video",
                key="p4_sl_motivo",
            )
        with col_s3:
            st.write("")
            st.write("")
            guardar_sl_btn = st.button(
                f"➕ Guardar ({len(candidatos_shortlist)})",
                key="p4_sl_guardar",
                width="stretch",
            )

        if guardar_sl_btn and candidatos_shortlist:
            for nombre_cand in candidatos_shortlist:
                fila_c = df_filtrado[df_filtrado["player"] == nombre_cand].iloc[0]
                guardar_en_shortlist(
                    jugador=str(nombre_cand),
                    equipo=str(fila_c.get("squad", "")),
                    liga=str(liga_sel),
                    temporada=str(temporada_sel),
                    pos=str(fila_c.get("pos", "")),
                    age=int(fila_c.get("age", 0)),
                    min_jugados=int(fila_c.get("min", 0)),
                    g_a_total=float(fila_c.get("g+a_total", 0.0)),
                    g_a_p90=float(fila_c.get("g+a_p90", 0.0)),
                    prioridad=prioridad_sl,
                    motivo=motivo_sl,
                )
            st.success("Shortlist actualizada en Supabase.")
            st.rerun()

        df_shortlist = cargar_shortlist_scouting()
        if df_shortlist.empty:
            st.info("Tu shortlist está vacía. Selecciona jugadores arriba y guárdalos.")
        else:
            st.dataframe(df_shortlist, width="stretch", hide_index=True)

            csv_sl = df_shortlist.to_csv(index=False).encode("utf-8")
            st.download_button(
                "⬇️ Exportar Shortlist (CSV)",
                data=csv_sl,
                file_name="shortlist_scouting.csv",
                mime="text/csv",
                key="p4_sl_csv",
            )

            col_del1, col_del2 = st.columns([3, 1])
            opciones_borrar = {
                f"#{r['id']} — {r['jugador']} ({r['liga']} · {r['temporada']})": int(r["id"])
                for _, r in df_shortlist.iterrows()
            }
            with col_del1:
                borrar_label = st.selectbox(
                    "Quitar candidato de la shortlist:",
                    list(opciones_borrar.keys()),
                    key="p4_sl_borrar_sel",
                )
            with col_del2:
                st.write("")
                st.write("")
                if st.button("🗑️ Quitar", key="p4_sl_borrar_btn", width="stretch"):
                    eliminar_de_shortlist(opciones_borrar[borrar_label])
                    st.rerun()

    with tab_prio:
        st.markdown("#### Priorización Híbrida (Percentiles + Shrinkage + Probabilidad)")
        st.caption(
            "Combina contracción empírica por minutos (shrinkage) para frenar muestras chicas, "
            "percentiles dentro de la muestra filtrada y una probabilidad logística relativa de sostener rendimiento."
        )

        col_p1, col_p2, col_p3 = st.columns([1.4, 1.4, 1.2])
        with col_p1:
            k_mins = st.slider(
                "Minutos de referencia (shrinkage k):",
                min_value=270,
                max_value=1800,
                value=900,
                step=90,
                key="p4_k_mins",
            )
        with col_p2:
            enfoque_edad = st.radio(
                "Enfoque de edad:",
                ["Sub-23 / Proyección", "Pico competitivo (~26 años)"],
                horizontal=False,
                key="p4_enfoque_edad",
            )
        with col_p3:
            top_n_prio = st.slider(
                "Candidatos a mostrar:",
                min_value=5,
                max_value=min(40, max(5, len(df_filtrado))),
                value=min(15, len(df_filtrado)),
                key="p4_top_n_prio",
            )

        with st.expander("Ajustar pesos del Score Compuesto", expanded=False):
            pw1, pw2, pw3, pw4 = st.columns(4)
            w_efi = pw1.slider("Eficiencia aj. (%)", 0, 100, 45, step=5, key="p4_w_efi")
            w_vol = pw2.slider("Volumen G+A (%)", 0, 100, 25, step=5, key="p4_w_vol")
            w_min = pw3.slider("Minutos (%)", 0, 100, 15, step=5, key="p4_w_min")
            w_edad = pw4.slider("Factor Edad (%)", 0, 100, 15, step=5, key="p4_w_edad")

        df_prio = calcular_priorizacion_hibrida(
            df_filtrado,
            k_minutos=float(k_mins),
            w_efi=float(w_efi),
            w_vol=float(w_vol),
            w_min=float(w_min),
            w_edad=float(w_edad),
            objetivo_sub23=(enfoque_edad == "Sub-23 / Proyección"),
        )

        lider_p = df_prio.iloc[0]
        m1, m2, m3 = st.columns(3)
        m1.metric("🏆 Top Score Prioridad", f"{lider_p['player']}", f"{lider_p['score_prioridad']:.1f} / 100")
        m2.metric("🎯 Prob. Rendimiento Relativa", f"{lider_p['prob_rendimiento_pct']:.1f}%", f"G+A/90 aj: {lider_p['g+a_p90_adj']:.2f}")
        m3.metric("📊 Percentil Eficiencia Aj.", f"P{lider_p['pct_efi_adj']:.0f}", f"{lider_p['squad']} · {int(lider_p['age'])}a")

        cols_prio = [
            c
            for c in [
                "player", "squad", "pos", "age", "min",
                "g+a_total", "g+a_p90", "g+a_p90_adj",
                "pct_efi_adj", "pct_vol", "pct_min", "pct_edad",
                "score_prioridad", "prob_rendimiento_pct",
            ]
            if c in df_prio.columns
        ]
        df_prio_top = df_prio[cols_prio].head(top_n_prio).copy()
        for col_r in ["g+a_p90", "g+a_p90_adj"]:
            if col_r in df_prio_top.columns:
                df_prio_top[col_r] = df_prio_top[col_r].round(2)
        for col_p in ["pct_efi_adj", "pct_vol", "pct_min", "pct_edad", "score_prioridad", "prob_rendimiento_pct"]:
            if col_p in df_prio_top.columns:
                df_prio_top[col_p] = df_prio_top[col_p].round(1)

        st.dataframe(df_prio_top, width="stretch", hide_index=True)

        st.markdown("##### Enviar candidato priorizado al Shortlist")
        cand_prio_list = df_prio_top["player"].tolist()
        cp1, cp2, cp3 = st.columns([2.2, 1.4, 1.2])
        with cp1:
            jug_prio_sel = st.selectbox("Jugador:", cand_prio_list, key="p4_prio_sl_jug")
        with cp2:
            prio_prio_sel = st.selectbox("Prioridad:", ["Alta", "Media", "Seguimiento"], key="p4_prio_sl_prio")
        with cp3:
            st.write("")
            st.write("")
            if st.button("➕ A Shortlist", key="p4_prio_sl_btn", width="stretch"):
                fila_p = df_filtrado[df_filtrado["player"] == jug_prio_sel].iloc[0]
                prob_val = float(df_prio[df_prio["player"] == jug_prio_sel]["prob_rendimiento_pct"].iloc[0])
                score_val = float(df_prio[df_prio["player"] == jug_prio_sel]["score_prioridad"].iloc[0])
                guardar_en_shortlist(
                    jugador=str(jug_prio_sel),
                    equipo=str(fila_p.get("squad", "")),
                    liga=str(liga_sel),
                    temporada=str(temporada_sel),
                    pos=str(fila_p.get("pos", "")),
                    age=int(fila_p.get("age", 0)),
                    min_jugados=int(fila_p.get("min", 0)),
                    g_a_total=float(fila_p.get("g+a_total", 0.0)),
                    g_a_p90=float(fila_p.get("g+a_p90", 0.0)),
                    prioridad=prio_prio_sel,
                    motivo=f"Score {score_val:.1f} | Prob {prob_val:.1f}% ({enfoque_edad})",
                )
                st.success(f"{jug_prio_sel} guardado en Shortlist.")
                st.rerun()

    with tab_notas:
        st.markdown("#### Cuaderno de Scouting Persistente")
        jugadores_nota = df_filtrado["player"].dropna().unique().tolist()
        jugador_foco = st.selectbox("Jugador principal del análisis:", jugadores_nota, key="p4_nota_jug")
        fila_jug = df_filtrado[df_filtrado["player"] == jugador_foco].iloc[0]

        c_n1, c_n2, c_n3 = st.columns(3)
        c_n1.metric("Edad / Minutos", f"{int(fila_jug.get('age', 0))} años", f"{int(fila_jug.get('min', 0))} min")
        c_n2.metric("Volumen G+A", f"{int(fila_jug.get('g+a_total', 0))}", f"{int(fila_jug.get('gls_total', 0))}G / {int(fila_jug.get('ast_total', 0))}A")
        c_n3.metric("Eficiencia G+A/90", f"{fila_jug.get('g+a_p90', 0):.2f}", fila_jug.get("perfil_scouting", ""))

        with st.form(key="form_guardar_nota", clear_on_submit=True):
            etiqueta_sel = st.selectbox(
                "Etiqueta de seguimiento:",
                ["Seguimiento", "Perfil interesante", "Revisar video", "Muestra corta / Precaución"],
            )
            nota_texto = st.text_area(
                "Tu lectura de scouting (contexto, muestra, vigencia y rol):",
                height=130,
                placeholder=f"Ej. {jugador_foco} ({fila_jug.get('squad', '')}) acumula {int(fila_jug.get('min', 0))} min en {temporada_sel} con {fila_jug.get('g+a_p90', 0):.2f} G+A/90...",
            )
            enviado = st.form_submit_button("💾 Guardar nota en Supabase")

            if enviado:
                if not nota_texto.strip():
                    st.warning("Escribe una nota antes de guardar.")
                else:
                    guardar_nota_scouting(
                        jugador=str(jugador_foco),
                        equipo=str(fila_jug.get("squad", "")),
                        liga=str(liga_sel),
                        temporada=str(temporada_sel),
                        etiqueta=etiqueta_sel,
                        nota=nota_texto,
                    )
                    st.success("Nota guardada en Supabase.")
                    st.rerun()

        st.markdown("---")
        st.markdown("##### Notas guardadas")
        solo_jugador_actual = st.checkbox(
            f"Mostrar solo notas de {jugador_foco}",
            value=True,
            key="p4_solo_jug_nota",
        )

        df_notas = cargar_notas_scouting(str(jugador_foco) if solo_jugador_actual else None)
        if df_notas.empty:
            st.info("Aún no hay notas guardadas para este filtro.")
        else:
            for _, row_n in df_notas.iterrows():
                col_txt, col_btn = st.columns([8.5, 1.5])
                with col_txt:
                    st.markdown(
                        f"**{row_n['jugador']}** · *{row_n['equipo']}* ({row_n['liga']} · {row_n['temporada']}) — "
                        f"`{row_n['etiqueta']}`"
                    )
                    st.write(row_n["nota"])
                    st.caption(f"Guardado: {row_n['creado_en']}")
                with col_btn:
                    if st.button("🗑️", key=f"del_nota_{row_n['id']}", help="Eliminar nota"):
                        eliminar_nota_scouting(int(row_n["id"]))
                        st.rerun()
                st.divider()

except Exception as e:
    st.error(f"No se pudo conectar o procesar los datos en este momento ({e}). Verifica `.env` y la conexión con Supabase.")