"""Análisis de la carga: microciclo (first block), mesociclo, carga aguda-crónica
y carga interna (next blocks).

Microciclo = calendar week, Monday to Sunday. The rules live in
``utils/load_engine.py``; this page only shows them.
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR))

from config import (  # noqa: E402
    CARGA_DIAS_MINIMOS_SEMANA,
    CARGA_SEMAFORO_AMARILLO,
    CARGA_SEMAFORO_VERDE,
    CARGA_SEMANAS_MEDIA,
    CARGA_SEMANAS_MEDIA_MINIMAS,
    CARGA_VMAX_AMARILLO_PCT,
    CARGA_VMAX_UMBRAL_PCT,
    LAYOUT,
    PAGE_ICON,
    PAGE_TITLE,
    REFERENCIA_MINUTOS_MINIMOS,
)
from utils import filtrar_solo_partidos, render_sidebar  # noqa: E402
from utils import load_engine as le  # noqa: E402
from utils import manual_references as manual_store  # noqa: E402

st.set_page_config(
    page_title=f"{PAGE_TITLE} - Análisis de la carga",
    page_icon=PAGE_ICON,
    layout=LAYOUT,
    initial_sidebar_state="collapsed",
)

POSITION_ORDER = ["Portero", "Defensa", "Lateral", "Centrocampista", "Delantero"]
COMPARE_MEAN = f"Media {CARGA_SEMANAS_MEDIA} microciclos anteriores"
COMPARE_PREV = "Microciclo anterior"
COMPARE_OTHER = "Otro microciclo"
GROUP_ALL = "Todos"
GROUP_STARTERS = f"Con partido ≥ {REFERENCIA_MINUTOS_MINIMOS}'"
GROUP_OTHERS = f"Partido < {REFERENCIA_MINUTOS_MINIMOS}' o sin partido"
TEAM = "Equipo (media por jugador)"
METRIC_LABELS = {metric.label: metric for metric in le.LOAD_METRICS}

# Chart colours (one hue for the bars, neutral ink for references,
# blue ↔ red diverging scale with a grey midpoint for the heatmap).
BAR = "#2a78d6"
BAR_SELECTED = "#104281"
BAR_INCOMPLETE = "#b7d3f6"
REFERENCE_INK = "#52514e"
BAND_FILL = "rgba(12, 163, 12, 0.10)"
DIVERGING = [
    [0.0, "#1c5cab"], [0.3, "#86b6ef"], [0.5, "#f0efec"], [0.7, "#f0a3a2"], [1.0, "#c42f2f"],
]
SEQUENTIAL = [[0.0, "#e6effb"], [1.0, "#104281"]]

MANUAL_TABLE_STATE = "prescription_manual_table"  # shared with Prescripción de la carga
MANUAL_ERROR_STATE = "prescription_manual_error"


def inject_styles() -> None:
    st.markdown(
        """
        <style>
        .load-hero {
            padding: 1.3rem 1.5rem;
            border-radius: 18px;
            background: linear-gradient(135deg, #102a43, #1f4e79);
            color: white;
            margin-bottom: 1rem;
        }
        .load-hero h1 { margin: 0; }
        .load-hero p { margin: .35rem 0 0; opacity: .82; }
        </style>
        """,
        unsafe_allow_html=True,
    )


# --- data ----------------------------------------------------------------------------

def _manual_speeds() -> dict[str, float]:
    """Max speeds typed by the staff in Prescripción (Drive), read once per session."""
    if MANUAL_TABLE_STATE not in st.session_state:
        try:
            st.session_state[MANUAL_TABLE_STATE] = manual_store.load_table()
            st.session_state.pop(MANUAL_ERROR_STATE, None)
        except manual_store.ManualReferencesError as error:
            st.session_state[MANUAL_TABLE_STATE] = manual_store.empty_table()
            st.session_state[MANUAL_ERROR_STATE] = str(error)
    saved = manual_store.values_for_metric(st.session_state[MANUAL_TABLE_STATE], "max_speed")
    return {player: entry["valor"] for player, entry in saved.items()}


@st.cache_data(show_spinner="Calculando la carga de cada microciclo…")
def build_loads(df: pd.DataFrame, manual_speeds: tuple) -> dict:
    daily = le.daily_loads(df, filtrar_solo_partidos(df).index)
    daily, hsr_factor, hsr_days = le.fix_hsr(daily)
    speed_refs = le.speed_references(daily, dict(manual_speeds))
    daily = le.add_speed_exposure(daily, speed_refs)
    weeks = le.team_weeks(daily)
    weekly = le.add_comparisons(le.weekly_loads(daily), weeks)
    team = le.add_comparisons(le.team_weekly(weekly), weeks)
    return {
        "daily": daily, "weeks": weeks, "weekly": weekly, "team": team,
        "speed_refs": speed_refs, "hsr_factor": hsr_factor, "hsr_days": hsr_days,
    }


# --- formatting --------------------------------------------------------------------

def fmt(value: float, unit: str) -> str:
    if value is None or pd.isna(value):
        return "—"
    if unit == "km/h":
        return f"{value:.1f} km/h".replace(".", ",")
    if unit == "nº":
        return f"{value:.0f}"
    return f"{value:,.0f} m".replace(",", ".")


def load_cell(value: float, reference: float, unit: str) -> str:
    """'🟢 104% · 2.310 m' (same style as the Prescripción semáforo)."""
    if value is None or pd.isna(value):
        return "⚪ Sin datos"
    pct = le.ratio_pct(value, reference)
    if pd.isna(pct):
        return f"— {fmt(value, unit)}"
    return f"{le.load_status(pct)} {pct:.0f}% · {fmt(value, unit)}"


def speed_cell(value: float, pct_of_max: float) -> str:
    if value is None or pd.isna(value):
        return "⚪ Sin datos"
    if pd.isna(pct_of_max):
        return f"— {fmt(value, 'km/h')}"
    return f"{le.speed_status(pct_of_max)} {pct_of_max:.0f}% · {fmt(value, 'km/h')}"


def change_cell(value: float, previous: float) -> str:
    pct = le.ratio_pct(value, previous)
    if pd.isna(value) or pd.isna(pct):
        return "—"
    return f"{le.load_status(pct)} {round(pct - 100):+d}%"


def ratio_cell(value: float, reference: float) -> str:
    pct = le.ratio_pct(value, reference)
    if pd.isna(value) or pd.isna(pct):
        return "—"
    return f"{le.load_status(pct)} {pct:.0f}%"


def _position_rank(position: str) -> int:
    return POSITION_ORDER.index(position) if position in POSITION_ORDER else len(POSITION_ORDER)


def _short(text: str, limit: int = 24) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


# --- comparison -------------------------------------------------------------------

def comparison(weeks: pd.DataFrame, week: pd.Timestamp, mode: str, other_week) -> dict:
    """Which microcycle(s) the selected one is compared with, in words."""
    labels = weeks.set_index("week")
    previous, window = le.comparison_weeks(weeks, week)
    if mode == COMPARE_MEAN:
        if window:
            span = f"{labels.loc[window[0], 'range_label']} … {labels.loc[window[-1], 'range_label']}"
            text = f"media de los {len(window)} microciclos completos anteriores ({span})"
        else:
            text = "media de microciclos anteriores (todavía no hay ninguno completo)"
        return {"text": text, "short": "vs media", "weeks": window}
    if mode == COMPARE_PREV:
        if previous is None:
            return {"text": "microciclo anterior (no hay ninguno completo)", "short": "vs anterior", "weeks": []}
        return {
            "text": f"microciclo anterior completo ({labels.loc[previous, 'label']})",
            "short": "vs anterior",
            "weeks": [previous],
        }
    return {
        "text": f"microciclo {labels.loc[other_week, 'label']}",
        "short": f"vs {labels.loc[other_week, 'range_label']}",
        "weeks": [other_week],
    }


def reference_values(frame: pd.DataFrame, week, mode: str, other_week) -> pd.DataFrame:
    """Reference value per player (index) and metric for the chosen comparison."""
    columns = le.METRIC_COLUMNS
    current = frame[frame["week"] == week].set_index("player")
    if mode == COMPARE_MEAN:
        reference = current[[f"{c}__mean" for c in columns]].set_axis(columns, axis=1)
        reference.loc[current["mean_weeks"] < CARGA_SEMANAS_MEDIA_MINIMAS] = np.nan
        return reference
    if mode == COMPARE_PREV:
        return current[[f"{c}__prev" for c in columns]].set_axis(columns, axis=1)
    return frame[frame["week"] == other_week].set_index("player")[columns]


# --- sections ------------------------------------------------------------------------

def render_week_context(data: dict, week: pd.Timestamp, compare: dict) -> None:
    info = data["weeks"].set_index("week").loc[week]
    days = le.week_days(data["daily"], week)
    st.caption(
        "🗓️ "
        + " · ".join(
            f"⚽ **{header}**" if is_match else header
            for header, is_match in zip(days["header"], days["is_match"])
        )
    )
    st.caption(
        f"Datos GPS: {info['training_days']} entrenamientos + {info['match_days']} "
        f"{'partido' if info['match_days'] == 1 else 'partidos'} · {info['players']} jugadores · "
        f"Comparación: {compare['text']}."
    )
    if not info["complete"]:
        st.warning(
            f"⚠️ Microciclo incompleto: solo hay {info['training_days'] + info['match_days']} días con "
            f"datos GPS (mínimo {CARGA_DIAS_MINIMOS_SEMANA}). Se muestra, pero su total no es "
            "representativo y no se usa como referencia para otros microciclos."
        )
    if not compare["weeks"]:
        st.info("ℹ️ No hay microciclos completos anteriores con los que comparar: se muestran los valores sin semáforo.")
    estimated = [day for day in data["hsr_days"] if day in set(days["date"])]
    if estimated:
        st.info(
            "ℹ️ HSR estimado el "
            + ", ".join(f"{day:%d/%m}" for day in estimated)
            + ": el archivo GPS trae el HSR vacío o incorrecto esos días, así que se calcula como "
            f"(vrange5 + vrange6) × {data['hsr_factor']:.2f}".replace(".", ",")
            + ", la proporción que tienen los días correctos."
        )


def render_team_summary(data: dict, week, mode: str, other_week, compare: dict) -> None:
    team = data["team"]
    weeks = data["weeks"]
    current = team[team["week"] == week]
    if current.empty:
        return
    current = current.iloc[0]
    reference = reference_values(team, week, mode, other_week)
    reference = reference.iloc[0] if not reference.empty else pd.Series(dtype=float)
    history = team.merge(weeks[["week", "complete"]], on="week")
    history = history[(history["week"] <= week) & history["complete"]].tail(8)

    st.subheader("Resumen del equipo")
    st.caption(
        "Media por jugador con datos en el microciclo. La pequeña gráfica muestra los últimos "
        "microciclos completos."
    )
    columns = st.columns(len(le.LOAD_METRICS))
    for column, metric in zip(columns, le.LOAD_METRICS):
        with column:
            if metric.is_peak:
                st.metric(
                    f"Exposición ≥{CARGA_VMAX_UMBRAL_PCT}% Vmax",
                    f"{int(current.get('exposed_players', 0))}/{int(current['players'])}",
                    delta=f"Vmax media {fmt(current[metric.column], metric.unit)}",
                    delta_color="off",
                    delta_arrow="off",
                    help=(
                        f"Jugadores que han alcanzado al menos un día ≥{CARGA_VMAX_UMBRAL_PCT}% de su "
                        "velocidad máxima de referencia en este microciclo."
                    ),
                    border=True,
                )
                continue
            pct = le.ratio_pct(current[metric.column], reference.get(metric.column))
            st.metric(
                metric.label,
                fmt(current[metric.column], metric.unit),
                delta=None if pd.isna(pct) else f"{le.load_status(pct)} {pct:.0f}% {compare['short']}",
                delta_color="off",
                delta_arrow="off",
                chart_data=history[metric.column].round(0).tolist() if len(history) > 1 else None,
                chart_type="bar",
                border=True,
            )


def roster(data: dict, week, compare: dict, position: str, group: str) -> pd.DataFrame:
    """Players of the selected microcycle (and of its comparison) after the filters."""
    weekly = data["weekly"]
    current = weekly[weekly["week"] == week].set_index("player")
    related = weekly[weekly["week"].isin([week, *compare["weeks"]])]
    players = related.groupby("player")["position"].agg(lambda s: next((p for p in s if p), ""))
    table = pd.DataFrame({"player": players.index, "position": players.to_numpy()})
    table["present"] = table["player"].isin(current.index)
    table["match_minutes"] = table["player"].map(current["match_minutes"])
    if position != "Todas":
        table = table[table["position"] == position]
    starters = table["match_minutes"] >= REFERENCIA_MINUTOS_MINIMOS
    if group == GROUP_STARTERS:
        table = table[starters]
    elif group == GROUP_OTHERS:
        table = table[~starters]
    table["_rank"] = table["position"].map(_position_rank)
    return table.sort_values(["_rank", "player"]).drop(columns="_rank").reset_index(drop=True)


def _days_label(row: pd.Series) -> str:
    if pd.isna(row.get("training_days")):
        return "—"
    return f"{int(row['training_days'])}E + {int(row['match_days'])}P"


def _minutes_label(value: float) -> str:
    return "—" if pd.isna(value) else f"{value:.0f}'"


def render_matrix(data: dict, week, mode: str, other_week, players: pd.DataFrame, compare: dict) -> None:
    weekly = data["weekly"]
    current = weekly[weekly["week"] == week].set_index("player")
    reference = reference_values(weekly, week, mode, other_week)
    rows = current.reindex(players["player"])
    reference = reference.reindex(players["player"])

    st.subheader("Matriz de carga por jugador")
    view = st.radio(
        "Vista",
        ["Todas las métricas", "Detalle de una métrica"],
        horizontal=True,
        key="load_matrix_view",
        label_visibility="collapsed",
    )
    if players.empty:
        st.info("No hay jugadores con estos filtros.")
        return

    if view == "Todas las métricas":
        table = pd.DataFrame({
            "Jugador": players["player"].to_numpy(),
            "Posición": players["position"].to_numpy(),
            "Días GPS": [_days_label(row) for _, row in rows.iterrows()],
            "Min. partido": rows["match_minutes"].map(_minutes_label).to_numpy(),
        })
        for metric in le.LOAD_METRICS:
            if metric.is_peak:
                table[metric.label] = [
                    speed_cell(value, pct) for value, pct in zip(rows[metric.column], rows["speed_pct"])
                ]
                table[f"Días ≥{CARGA_VMAX_UMBRAL_PCT}%"] = rows["exposure_days"].map(
                    lambda value: "—" if pd.isna(value) else f"{int(value)}"
                ).to_numpy()
            else:
                table[metric.label] = [
                    load_cell(value, ref, metric.unit)
                    for value, ref in zip(rows[metric.column], reference[metric.column])
                ]
        st.caption(
            f"Carga del microciclo (entrenos + partido) y % {compare['short']}: "
            f"🟢 {CARGA_SEMAFORO_VERDE[0]}–{CARGA_SEMAFORO_VERDE[1]}% · "
            f"🟡 {CARGA_SEMAFORO_AMARILLO[0]}–{CARGA_SEMAFORO_VERDE[0]}% o "
            f"{CARGA_SEMAFORO_VERDE[1]}–{CARGA_SEMAFORO_AMARILLO[1]}% · 🔴 fuera de ese rango · "
            "— sin referencia · ⚪ sin datos GPS. Velocidad máxima: máxima de la semana y % de la Vmax "
            f"del jugador (🟢 ≥{CARGA_VMAX_UMBRAL_PCT}% · 🟡 {CARGA_VMAX_AMARILLO_PCT}–"
            f"{CARGA_VMAX_UMBRAL_PCT}% · 🔴 < {CARGA_VMAX_AMARILLO_PCT}%). "
            "Días GPS: E = entrenamientos, P = partidos."
        )
        st.dataframe(table, hide_index=True, width="stretch")
        return

    metric = METRIC_LABELS[
        st.selectbox("Métrica", list(METRIC_LABELS), key="load_detail_metric")
    ]
    column, unit = metric.column, metric.unit
    days = le.week_days(data["daily"], week).set_index("date")["header"]
    number_format = "%.1f" if unit == "km/h" else "%.0f"
    table = pd.DataFrame({
        "Jugador": players["player"].to_numpy(),
        "Posición": players["position"].to_numpy(),
        f"Semana ({unit})": rows[column].to_numpy(),
    })
    if metric.is_peak:
        speed_refs = data["speed_refs"].set_index("player")
        table["% Vmax"] = [
            "—" if pd.isna(pct) else f"{le.speed_status(pct)} {pct:.0f}%" for pct in rows["speed_pct"]
        ]
        table[f"Días ≥{CARGA_VMAX_UMBRAL_PCT}%"] = rows["exposure_days"].to_numpy()
        table["Vmax referencia (km/h)"] = players["player"].map(speed_refs["reference"]).to_numpy()
        table["Origen Vmax"] = players["player"].map(speed_refs["origin"]).fillna("—").to_numpy()
    table["% cambio"] = [
        change_cell(value, previous) for value, previous in zip(rows[column], rows[f"{column}__prev"])
    ]
    table[f"Sem. anterior ({unit})"] = rows[f"{column}__prev"].to_numpy()
    table[f"Media {CARGA_SEMANAS_MEDIA} sem. ({unit})"] = rows[f"{column}__mean"].to_numpy()
    table["Semana vs media"] = [
        ratio_cell(value, mean) if n >= CARGA_SEMANAS_MEDIA_MINIMAS else "—"
        for value, mean, n in zip(rows[column], rows[f"{column}__mean"], rows["mean_weeks"].fillna(0))
    ]
    table["Microciclos en la media"] = rows["mean_weeks"].to_numpy()
    if mode == COMPARE_OTHER:
        table[compare["short"]] = [
            ratio_cell(value, ref) for value, ref in zip(rows[column], reference[column])
        ]
    if not metric.is_peak:
        table[f"Pico diario ({unit})"] = rows[f"{column}__peak"].to_numpy()
    table["Día del pico"] = rows[f"{column}__peak_date"].map(lambda day: days.get(day, "—")).to_numpy()

    st.caption(
        f"Semana = {'máxima del microciclo' if metric.is_peak else 'suma de entrenos + partido'}. "
        "% cambio = respecto al microciclo completo anterior. Media = microciclos completos anteriores "
        f"(máx. {CARGA_SEMANAS_MEDIA}, sin contar el actual; las semanas sin datos del jugador no cuentan "
        f"como 0). Semáforo con al menos {CARGA_SEMANAS_MEDIA_MINIMAS} microciclos en la media. "
        "Pico = el día más alto del microciclo."
    )
    st.dataframe(
        table,
        hide_index=True,
        width="stretch",
        column_config={
            name: st.column_config.NumberColumn(format=number_format)
            for name in table.columns
            if f"({unit})" in name
        },
    )


def _week_axis(weeks: pd.DataFrame) -> list[str]:
    limit = 24 if len(weeks) <= 6 else 13
    return [
        f"{'⚠️ ' if not complete else ''}{label}<br>{_short(matches, limit)}"
        for label, matches, complete in zip(weeks["range_label"], weeks["matches"], weeks["complete"])
    ]


def evolution_figure(series: pd.DataFrame, weeks: pd.DataFrame, metric, week, who: str) -> go.Figure:
    """Bars per microcycle with the mean of the previous ones and the green zone."""
    frame = weeks.merge(series, on="week", how="left")
    frame["axis"] = _week_axis(frame)
    colors = [
        BAR_SELECTED if w == week else (BAR if complete else BAR_INCOMPLETE)
        for w, complete in zip(frame["week"], frame["complete"])
    ]
    patterns = ["" if complete else "/" for complete in frame["complete"]]
    fig = go.Figure()

    if metric.is_peak:
        values = frame["speed_pct"]
        hover_extra = (
            frame["exposure_days"].map(lambda v: "" if pd.isna(v) else f"<br>Días ≥{CARGA_VMAX_UMBRAL_PCT}%: {int(v)}")
            if "exposure_days" in frame
            else frame["exposed_players"].map(lambda v: "" if pd.isna(v) else f"<br>Jugadores ≥{CARGA_VMAX_UMBRAL_PCT}%: {int(v)}")
        )
        fig.add_bar(
            x=frame["axis"], y=values, name="% de su Vmax (máxima de la semana)",
            marker=dict(color=colors, pattern=dict(shape=patterns), cornerradius=4),
            customdata=np.stack([frame[metric.column].map(lambda v: fmt(v, "km/h")), hover_extra], axis=-1),
            hovertemplate="%{x}<br><b>%{y:.0f}% Vmax</b> · %{customdata[0]}%{customdata[1]}<extra></extra>",
        )
        fig.add_hline(
            y=CARGA_VMAX_UMBRAL_PCT, line=dict(color=REFERENCE_INK, dash="dash", width=2),
            annotation_text=f"Umbral {CARGA_VMAX_UMBRAL_PCT}%", annotation_position="top left",
        )
        low = np.nanmin(values) if values.notna().any() else 80
        fig.update_yaxes(title="% de la Vmax del jugador", range=[min(75, low - 3), 102])
    else:
        mean = frame[f"{metric.column}__mean"].where(frame["mean_weeks"] >= CARGA_SEMANAS_MEDIA_MINIMAS)
        low, high = CARGA_SEMAFORO_VERDE
        fig.add_scatter(
            x=frame["axis"], y=mean * high / 100, mode="lines", line=dict(width=0),
            hoverinfo="skip", showlegend=False,
        )
        fig.add_scatter(
            x=frame["axis"], y=mean * low / 100, mode="lines", line=dict(width=0),
            fill="tonexty", fillcolor=BAND_FILL, hoverinfo="skip",
            name=f"Zona verde ({low}–{high}% de la media)",
        )
        fig.add_bar(
            x=frame["axis"], y=frame[metric.column], name="Carga del microciclo",
            marker=dict(color=colors, pattern=dict(shape=patterns), cornerradius=4),
            customdata=np.stack([
                frame[metric.column].map(lambda v: fmt(v, metric.unit)),
                [
                    "" if pd.isna(p) else f"<br>{le.load_status(p)} {p:.0f}% de la media"
                    for p in (frame[metric.column] / mean * 100)
                ],
            ], axis=-1),
            hovertemplate="%{x}<br><b>%{customdata[0]}</b>%{customdata[1]}<extra></extra>",
        )
        fig.add_scatter(
            x=frame["axis"], y=mean, mode="lines+markers",
            name=f"Media {CARGA_SEMANAS_MEDIA} microciclos anteriores",
            line=dict(color=REFERENCE_INK, width=2, dash="dash"), marker=dict(size=8),
            customdata=mean.map(lambda v: fmt(v, metric.unit)),
            hovertemplate="Media anterior: %{customdata}<extra></extra>",
        )
        fig.update_yaxes(title=f"{metric.label} ({metric.unit})", rangemode="tozero")

    fig.update_layout(
        title=f"{metric.label} · {who}",
        height=440,
        bargap=0.35,
        hovermode="closest",
        margin=dict(t=70, b=10),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        xaxis=dict(type="category", tickangle=0 if len(frame) <= 8 else -35, tickfont=dict(size=11)),
    )
    return fig


def render_evolution(data: dict, week, players: pd.DataFrame) -> None:
    st.subheader("Evolución por microciclo")
    c1, c2, c3 = st.columns([1.4, 1.4, 1])
    who = c1.selectbox("Ver", [TEAM, *players["player"]], key="load_evolution_who")
    metric = METRIC_LABELS[c2.selectbox("Métrica", list(METRIC_LABELS), key="load_evolution_metric")]
    with c3:
        st.write("")
        complete_only = st.toggle("Solo microciclos completos", key="load_evolution_complete")
    weeks = data["weeks"]
    if complete_only:
        weeks = weeks[weeks["complete"] | (weeks["week"] == week)]
    series = data["team"] if who == TEAM else data["weekly"][data["weekly"]["player"] == who]
    fig = evolution_figure(series.drop(columns="player"), weeks, metric, week, who)
    st.plotly_chart(fig, width="stretch")
    if metric.is_peak:
        st.caption(
            f"Máxima de cada semana como % de la Vmax del jugador (equipo = media). Línea = umbral de "
            f"exposición ({CARGA_VMAX_UMBRAL_PCT}%). Barra oscura = microciclo seleccionado; rayadas = incompletos."
        )
    else:
        st.caption(
            "Barra oscura = microciclo seleccionado; barras claras rayadas = microciclos incompletos "
            "(no cuentan en la media). Línea discontinua = media de los microciclos completos anteriores; "
            "zona verde = rango 🟢 del semáforo."
        )


def heatmap_figure(weekly: pd.DataFrame, weeks: pd.DataFrame, order: list, metric, as_pct: bool) -> go.Figure:
    """Players × microcycles, coloured by % of their mean (or % Vmax) or by the weekly value."""
    column = metric.column
    values = weekly.pivot_table(index="player", columns="week", values=column, aggfunc="first")
    if as_pct:
        if metric.is_peak:
            z = weekly.pivot_table(index="player", columns="week", values="speed_pct", aggfunc="first")
        else:
            valid = weekly.assign(
                _pct=np.where(
                    weekly["mean_weeks"] >= CARGA_SEMANAS_MEDIA_MINIMAS,
                    weekly[column] / weekly[f"{column}__mean"] * 100,
                    np.nan,
                )
            )
            z = valid.pivot_table(index="player", columns="week", values="_pct", aggfunc="first")
    else:
        z = values
    z = z.reindex(index=order, columns=list(weeks["week"]))
    if as_pct:  # microcycles without enough previous ones have no % at all
        z = z.loc[:, z.notna().any()]
        weeks = weeks[weeks["week"].isin(z.columns)]
    values = values.reindex(index=order, columns=list(weeks["week"]))
    text = z.map(
        lambda v: "" if pd.isna(v) else (f"{v:.0f}%" if as_pct else fmt(v, metric.unit).split(" ")[0])
    )
    hover_values = values.map(lambda v: fmt(v, metric.unit))

    if as_pct and not metric.is_peak:
        scale = dict(colorscale=DIVERGING, zmin=50, zmax=150, zmid=100)
        colorbar = "% vs media"
    elif as_pct:
        scale = dict(colorscale=SEQUENTIAL, zmin=75, zmax=100)
        colorbar = "% Vmax"
    else:
        scale = dict(colorscale=SEQUENTIAL)
        colorbar = metric.unit
    x_axis = _week_axis(weeks)
    fig = go.Figure(
        go.Heatmap(
            z=z.to_numpy(dtype=float), x=x_axis, y=order, text=text.to_numpy(),
            texttemplate="%{text}", textfont=dict(size=11),
            customdata=hover_values.to_numpy(), xgap=2, ygap=2,
            hovertemplate="<b>%{y}</b><br>%{x}<br>%{customdata} · %{text}<extra></extra>",
            colorbar=dict(title=colorbar), **scale,
        )
    )
    fig.update_layout(
        height=max(320, 30 * len(order) + 140),
        margin=dict(t=20, b=10),
        xaxis=dict(type="category", side="top", showgrid=False),
        yaxis=dict(autorange="reversed", showgrid=False),
    )
    return fig


def render_heatmap(data: dict, week, players: pd.DataFrame) -> None:
    st.subheader("Histórico del equipo · mapa de calor")
    c1, c2, c3 = st.columns([1.4, 1.4, 1])
    metric = METRIC_LABELS[c1.selectbox("Métrica", list(METRIC_LABELS), key="load_heatmap_metric")]
    pct_label = "% de su Vmax" if metric.is_peak else f"% vs media {CARGA_SEMANAS_MEDIA} anteriores"
    mode = c2.radio("Mostrar", [pct_label, "Valor semanal"], horizontal=True, key="load_heatmap_mode")
    with c3:
        st.write("")
        complete_only = st.toggle("Solo microciclos completos", value=True, key="load_heatmap_complete")
    weeks = data["weeks"]
    if complete_only:
        weeks = weeks[weeks["complete"] | (weeks["week"] == week)]
    weekly = data["weekly"][data["weekly"]["player"].isin(players["player"])]
    if weekly.empty or weeks.empty or players.empty:
        st.info("No hay datos para el mapa de calor.")
        return
    fig = heatmap_figure(weekly, weeks, list(players["player"]), metric, mode == pct_label)
    st.plotly_chart(fig, width="stretch")
    if mode == pct_label and not metric.is_peak:
        st.caption(
            "Azul = por debajo de su media, gris = en su media, rojo = por encima. Vacío = sin datos "
            f"o con menos de {CARGA_SEMANAS_MEDIA_MINIMAS} microciclos anteriores para la media. "
            "Sirve para ver de un vistazo quién acumula varias semanas altas o bajas seguidas."
        )


def render_daily_detail(data: dict, week, players: pd.DataFrame) -> None:
    with st.expander("📅 Detalle diario del microciclo"):
        metric = METRIC_LABELS[st.selectbox("Métrica", list(METRIC_LABELS), key="load_daily_metric")]
        daily = data["daily"]
        daily = daily[(daily["week"] == week) & daily["player"].isin(players["player"])]
        if daily.empty:
            st.info("No hay datos diarios para estos jugadores.")
            return
        headers = le.week_days(data["daily"], week).set_index("date")["header"]
        table = daily.pivot_table(index="player", columns="date", values=metric.column, aggfunc="first")
        table = table.reindex(index=[p for p in players["player"] if p in table.index])
        table.columns = [headers.get(day, f"{day:%d/%m}") for day in table.columns]
        day_columns = list(table.columns)
        table["Microciclo"] = table[day_columns].max(axis=1) if metric.is_peak else table[day_columns].sum(axis=1, min_count=1)

        def highlight_peak(row: pd.Series) -> list[str]:
            peak = row.max()
            return [
                "background-color: #cde2fb; color: #0b0b0b; font-weight: 600"
                if pd.notna(value) and value == peak else ""
                for value in row
            ]

        number = "{:.1f}" if metric.is_peak else "{:,.0f}"
        styled = (
            table.style.format(lambda v: "—" if pd.isna(v) else number.format(v).replace(",", "."))
            .apply(highlight_peak, axis=1, subset=day_columns)
        )
        st.dataframe(styled, width="stretch")
        st.caption(f"{metric.label} ({metric.unit}) por día. Celda resaltada = pico del jugador (su día más alto).")


def render_microcycle(data: dict) -> None:
    weeks = data["weeks"]
    if weeks.empty:
        st.info("No hay datos GPS para calcular microciclos.")
        return
    labels = weeks.set_index("week")
    options = list(weeks["week"])[::-1]

    def week_label(week) -> str:
        row = labels.loc[week]
        return ("" if row["complete"] else "⚠️ ") + row["label"]

    c1, c2, c3, c4, c5 = st.columns([2.2, 1.7, 2.0, 1.2, 1.6])
    week = c1.selectbox("Microciclo", options, format_func=week_label, key="load_week",
                        help="Semana de lunes a domingo. ⚠️ = incompleto (pocos días con datos GPS).")
    mode = c2.selectbox("Comparar con", [COMPARE_MEAN, COMPARE_PREV, COMPARE_OTHER], key="load_compare")
    other_options = [w for w in options if w != week]
    other_week = None
    with c3:
        if mode == COMPARE_OTHER and other_options:
            other_week = st.selectbox("Microciclo a comparar", other_options, format_func=week_label,
                                      key="load_other_week")
        else:
            st.selectbox("Microciclo a comparar", ["—"], disabled=True, key="load_other_week_disabled")
    if mode == COMPARE_OTHER and other_week is None:
        mode = COMPARE_PREV
    positions = sorted(
        {p for p in data["weekly"]["position"] if p}, key=lambda p: (_position_rank(p), p)
    )
    position = c4.selectbox("Posición", ["Todas", *positions], key="load_position")
    group = c5.selectbox("Jugadores", [GROUP_ALL, GROUP_STARTERS, GROUP_OTHERS], key="load_group",
                         help="Según los minutos de partido del microciclo (útil para separar titulares de suplentes).")

    compare = comparison(weeks, week, mode, other_week)
    render_week_context(data, week, compare)
    render_team_summary(data, week, mode, other_week, compare)
    players = roster(data, week, compare, position, group)
    render_matrix(data, week, mode, other_week, players, compare)
    render_evolution(data, week, players)
    render_heatmap(data, week, players)
    render_daily_detail(data, week, players)


def render_coming_soon(title: str, text: str) -> None:
    st.subheader(title)
    st.info(f"🚧 Próximamente. {text}")


def main() -> None:
    if not st.session_state.get("autenticado", False):
        st.warning("⚠️ Por favor, inicia sesión desde la página principal")
        st.stop()

    render_sidebar()
    inject_styles()
    st.markdown(
        '<div class="load-hero"><h1>📈 Análisis de la carga</h1>'
        "<p>Carga semanal de cada jugador, su evolución y comparación entre microciclos</p></div>",
        unsafe_allow_html=True,
    )
    df = st.session_state.get("df_procesado")
    if not isinstance(df, pd.DataFrame) or df.empty:
        st.info("Carga los datos GPS desde la página principal para ver el análisis de la carga.")
        st.stop()

    data = build_loads(df, tuple(sorted(_manual_speeds().items())))
    microcycle, mesocycle, acute_chronic, internal = st.tabs(
        ["🗓️ Microciclo", "📆 Mesociclo", "⚖️ Carga aguda-crónica", "❤️ Carga interna"]
    )
    with microcycle:
        render_microcycle(data)
    with mesocycle:
        render_coming_soon(
            "Mesociclo",
            "Agrupación de microciclos en bloques, evolución de la carga y comparación entre mesociclos.",
        )
    with acute_chronic:
        render_coming_soon(
            "Carga aguda-crónica",
            "Relación entre la carga de la última semana y la de las últimas 4 semanas de cada jugador, "
            "con zonas de riesgo.",
        )
    with internal:
        render_coming_soon(
            "Carga interna",
            "RPE de sesión × minutos y bienestar. Nota: ahora mismo los archivos GPS llegan con la "
            "columna RPE vacía.",
        )


if __name__ == "__main__":
    main()
