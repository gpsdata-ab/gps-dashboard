"""Weekly (microcycle) training-load calculations for "Análisis de la carga".

Plain pandas, no Streamlit, so the rules can be tested and reused by the
next blocks (mesociclo, carga aguda-crónica).

Definitions:

* Microcycle = calendar week, Monday to Sunday (``week`` = its Monday).
* Daily load = one row per player and day ('Total' rows only; a day with
  two sessions is added up). Max speed is the day's maximum.
* Weekly load = sum of the days (sessions + match); max speed = the week's
  maximum. "Pico" = the highest single day of the week.
* A microcycle is *complete* when the team has GPS data on at least
  ``CARGA_DIAS_MINIMOS_SEMANA`` days. Only complete microcycles are used as
  comparison (previous microcycle and N-week mean), so missing files never
  look like a drop in load.
* Mean of the last N weeks = the N complete microcycles before the selected
  one (the selected one is never included).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np
import pandas as pd

from config import (
    CARGA_DIAS_MINIMOS_SEMANA,
    CARGA_HSR_RATIO_MINIMO,
    CARGA_SEMAFORO_AMARILLO,
    CARGA_SEMAFORO_VERDE,
    CARGA_SEMANAS_MEDIA,
    CARGA_VMAX_AMARILLO_PCT,
    CARGA_VMAX_UMBRAL_PCT,
)

from .reference_engine import keep_total_rows


@dataclass(frozen=True)
class LoadMetric:
    column: str
    label: str
    unit: str
    is_peak: bool = False  # weekly value = maximum of the week, not the sum


LOAD_METRICS = (
    LoadMetric("total_distance", "Distancia total", "m"),
    LoadMetric("hsr", "HSR", "m"),
    LoadMetric("distance_vrange6", "Distancia sprint", "m"),
    LoadMetric("sprints", "Nº sprints", "nº"),
    LoadMetric("hmld", "HMLD", "m"),
    LoadMetric("max_speed", "Velocidad máxima", "km/h", is_peak=True),
)
METRIC_COLUMNS = [metric.column for metric in LOAD_METRICS]
METRICS_BY_COLUMN = {metric.column: metric for metric in LOAD_METRICS}
HSR_BANDS = ("distance_vrange5", "distance_vrange6")

DAILY_COLUMNS = [
    "player", "position", "date", "week", "is_match", "session", "minutes",
    *METRIC_COLUMNS, "hsr_bands", "hsr_estimated",
]
WEEKDAYS_ES = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]


# --- labels ------------------------------------------------------------------

def week_start(dates: pd.Series) -> pd.Series:
    """Monday of each date's week."""
    days = pd.to_datetime(dates, errors="coerce", format="mixed").dt.normalize()
    return days - pd.to_timedelta(days.dt.weekday, unit="D")


def session_name(text: object) -> str:
    """Short day name from the GPS session: 'S24 pretemporada Històrics' -> 'Amistoso Històrics'."""
    name = "" if text is None or (isinstance(text, float) and np.isnan(text)) else str(text)
    name = re.sub(r"^\s*S\d+\s+", "", name).strip()
    name = re.sub(r"(?i)\bpre\s*temporada\b\s*", "Amistoso ", name).strip()
    if re.fullmatch(r"(?i)sesi[oó]n de entrenamiento", name):
        return "Entrenamiento"
    return name


def week_range_label(week: pd.Timestamp) -> str:
    """'14–20/09' or '31/08–06/09'."""
    end = week + pd.Timedelta(days=6)
    if week.month == end.month:
        return f"{week:%d}–{end:%d/%m}"
    return f"{week:%d/%m}–{end:%d/%m}"


# --- daily loads ---------------------------------------------------------------

def _join_names(values: pd.Series) -> str:
    names = [name for name in dict.fromkeys(map(session_name, values)) if name]
    return " + ".join(names)


def daily_loads(df: pd.DataFrame, match_index: pd.Index | None = None) -> pd.DataFrame:
    """One row per player and day with the load metrics.

    ``match_index`` holds the index labels of ``df`` rows that are matches
    (e.g. ``filtrar_solo_partidos(df).index``).
    """
    if df is None or df.empty or not {"player", "date"}.issubset(df.columns):
        return pd.DataFrame(columns=DAILY_COLUMNS)
    rows = keep_total_rows(df)
    names = rows["player"].astype(str).str.strip()
    rows = rows[rows["player"].notna() & names.ne("") & names.ne("0")].copy()
    rows["date"] = pd.to_datetime(rows["date"], errors="coerce", format="mixed").dt.normalize()
    rows = rows[rows["date"].notna()]
    rows["is_match"] = rows.index.isin(match_index if match_index is not None else [])
    for column in (*METRIC_COLUMNS, *HSR_BANDS, "time"):
        rows[column] = pd.to_numeric(rows[column], errors="coerce") if column in rows else np.nan
    for column in ("position", "session"):
        if column not in rows:
            rows[column] = ""
    rows["hsr_bands"] = rows[list(HSR_BANDS)].sum(axis=1, min_count=1)
    if rows.empty:
        return pd.DataFrame(columns=DAILY_COLUMNS)

    daily = rows.groupby(["player", "date"], as_index=False).agg(
        position=("position", lambda s: next((p for p in s if isinstance(p, str) and p.strip()), "")),
        session=("session", _join_names),
        is_match=("is_match", "any"),
        minutes=("time", "sum"),
        hsr_bands=("hsr_bands", "sum"),
        **{
            column: (column, "max" if METRICS_BY_COLUMN[column].is_peak else "sum")
            for column in METRIC_COLUMNS
        },
    )
    daily["week"] = week_start(daily["date"])
    daily["hsr_estimated"] = False
    return daily[DAILY_COLUMNS].sort_values(["date", "player"]).reset_index(drop=True)


def fix_hsr(
    daily: pd.DataFrame, min_ratio: float = CARGA_HSR_RATIO_MINIMO
) -> tuple[pd.DataFrame, float, list[pd.Timestamp]]:
    """Estimate HSR on days where the GPS export left it empty or wrong.

    On correct days the team's HSR is a stable share of the distance in the
    two top speed bands (vrange5 + vrange6). A day whose HSR is below
    ``min_ratio`` of those bands is treated as a broken export: every
    player's HSR that day becomes (vrange5 + vrange6) × that stable share.

    Returns the corrected frame, the share used and the corrected days.
    """
    if daily.empty:
        return daily.copy(), 1.0, []
    by_day = daily.groupby("date")[["hsr", "hsr_bands"]].sum()
    ratio = by_day["hsr"] / by_day["hsr_bands"].where(by_day["hsr_bands"] > 0)
    broken = sorted(ratio.index[ratio < min_ratio])
    healthy = by_day.loc[ratio.index[ratio >= min_ratio]]
    factor = (
        float(healthy["hsr"].sum() / healthy["hsr_bands"].sum())
        if healthy["hsr_bands"].sum() > 0
        else 1.0
    )
    fixed = daily.copy()
    estimated = fixed["date"].isin(broken)
    fixed.loc[estimated, "hsr"] = fixed.loc[estimated, "hsr_bands"] * factor
    fixed["hsr_estimated"] = estimated
    return fixed, factor, broken


# --- max speed reference and exposure -----------------------------------------------

def speed_references(daily: pd.DataFrame, manual: dict[str, float] | None = None) -> pd.DataFrame:
    """Each player's reference max speed: a manual value or the highest one recorded."""
    columns = ["player", "reference", "origin"]
    speeds = daily.dropna(subset=["max_speed"])
    speeds = speeds[speeds["max_speed"] > 0]
    rows = []
    if not speeds.empty:
        best = speeds.loc[speeds.groupby("player")["max_speed"].idxmax()]
        for _, row in best.iterrows():
            rows.append({
                "player": row["player"],
                "reference": float(row["max_speed"]),
                "origin": f"Máxima registrada · {row['date']:%d/%m/%y}",
            })
    references = pd.DataFrame(rows, columns=columns)
    for player, value in (manual or {}).items():
        if value is None or pd.isna(value) or value <= 0:
            continue
        mask = references["player"] == player
        if mask.any():
            recorded = references.loc[mask, "reference"].iloc[0]
            references.loc[mask, ["reference", "origin"]] = [
                float(value), f"✏️ Manual (registrada: {recorded:.1f})".replace(".", ",")
            ]
        else:
            references.loc[len(references)] = [player, float(value), "✏️ Manual"]
    return references


def add_speed_exposure(
    daily: pd.DataFrame, references: pd.DataFrame, threshold_pct: float = CARGA_VMAX_UMBRAL_PCT
) -> pd.DataFrame:
    """Add each day's speed as % of the player's reference and whether it reached the threshold."""
    result = daily.copy()
    reference = result["player"].map(references.set_index("player")["reference"])
    result["speed_pct"] = result["max_speed"] / reference * 100
    result["exposed"] = result["speed_pct"] >= threshold_pct
    return result


# --- weeks -----------------------------------------------------------------------------

WEEK_COLUMNS = [
    "week", "training_days", "match_days", "players", "complete",
    "matches", "range_label", "label",
]


def team_weeks(daily: pd.DataFrame, min_days: int = CARGA_DIAS_MINIMOS_SEMANA) -> pd.DataFrame:
    """One row per microcycle with data: days recorded, matches and a label."""
    rows = []
    for week, week_rows in daily.groupby("week"):
        days = week_rows.groupby("date").agg(is_match=("is_match", "any"), session=("session", "first"))
        match_names = [session_name(name) or "Partido" for name in days.loc[days["is_match"], "session"]]
        if len(match_names) > 2:
            matches = f"{len(match_names)} partidos"
        else:
            matches = " + ".join(match_names) if match_names else "Sin partido"
        range_label = week_range_label(week)
        training_days = int((~days["is_match"]).sum())
        match_days = int(days["is_match"].sum())
        rows.append({
            "week": week,
            "training_days": training_days,
            "match_days": match_days,
            "players": int(week_rows["player"].nunique()),
            "complete": training_days + match_days >= min_days,
            "matches": matches,
            "range_label": range_label,
            "label": f"{range_label} · {matches}",
        })
    return pd.DataFrame(rows, columns=WEEK_COLUMNS).sort_values("week").reset_index(drop=True)


def comparison_weeks(
    weeks: pd.DataFrame, week: pd.Timestamp, n_weeks: int = CARGA_SEMANAS_MEDIA
) -> tuple[pd.Timestamp | None, list[pd.Timestamp]]:
    """Previous complete microcycle and the last ``n_weeks`` complete ones before ``week``."""
    prior = sorted(weeks.loc[weeks["complete"] & (weeks["week"] < week), "week"])
    return (prior[-1] if prior else None), prior[-n_weeks:]


def week_days(daily: pd.DataFrame, week: pd.Timestamp) -> pd.DataFrame:
    """Days of one microcycle: date, weekday, day name and whether it was a match."""
    rows = daily[daily["week"] == week]
    days = rows.groupby("date").agg(
        is_match=("is_match", "any"), session=("session", "first"), players=("player", "nunique")
    ).reset_index()
    days["name"] = [
        (session_name(s) or "Partido") if m else (session_name(s) or "Entrenamiento")
        for s, m in zip(days["session"], days["is_match"])
    ]
    days["header"] = [
        f"{WEEKDAYS_ES[d.weekday()]} {d:%d/%m} · {name}" for d, name in zip(days["date"], days["name"])
    ]
    return days


# --- weekly loads and comparisons ----------------------------------------------

def weekly_loads(daily: pd.DataFrame) -> pd.DataFrame:
    """One row per player and microcycle: weekly load, daily peak and context.

    For each metric ``m``: ``m`` (week total, or week maximum for speed),
    ``m__peak`` (highest single day) and ``m__peak_date``.
    """
    keys = ["player", "week"]
    if daily.empty:
        return pd.DataFrame(columns=[*keys, "position", *METRIC_COLUMNS])
    grouped = daily.groupby(keys)
    weekly = grouped.agg(
        position=("position", lambda s: next((p for p in s if p), "")),
        training_days=("is_match", lambda s: int((~s.astype(bool)).sum())),
        match_days=("is_match", "sum"),
        hsr_estimated=("hsr_estimated", "any"),
    )
    weekly["match_minutes"] = daily[daily["is_match"]].groupby(keys)["minutes"].sum()
    if "exposed" in daily:
        weekly["exposure_days"] = grouped["exposed"].sum().astype(int)
        weekly["speed_pct"] = grouped["speed_pct"].max()
    for metric in LOAD_METRICS:
        column = metric.column
        weekly[column] = grouped[column].max() if metric.is_peak else grouped[column].sum(min_count=1)
        valid = daily.dropna(subset=[column])
        if valid.empty:
            weekly[f"{column}__peak"] = np.nan
            weekly[f"{column}__peak_date"] = pd.NaT
            continue
        peak_rows = valid.loc[valid.groupby(keys)[column].idxmax()].set_index(keys)
        weekly[f"{column}__peak"] = peak_rows[column]
        weekly[f"{column}__peak_date"] = peak_rows["date"]
    weekly["match_days"] = weekly["match_days"].astype(int)
    return weekly.reset_index()


def add_comparisons(
    weekly: pd.DataFrame, weeks: pd.DataFrame, n_weeks: int = CARGA_SEMANAS_MEDIA
) -> pd.DataFrame:
    """Add, per row, the previous complete microcycle and the N-week mean.

    New columns per metric ``m``: ``m__prev`` and ``m__mean``; plus
    ``prev_week`` and ``mean_weeks`` (how many microcycles the player has in
    the mean: weeks where they have no data are skipped, not counted as 0).
    """
    result = weekly.copy()
    for column in METRIC_COLUMNS:
        result[f"{column}__prev"] = np.nan
        result[f"{column}__mean"] = np.nan
    result["prev_week"] = pd.NaT
    result["mean_weeks"] = 0
    indexed = weekly.set_index(["player", "week"])
    for week in result["week"].unique():
        rows = result.index[result["week"] == week]
        players = result.loc[rows, "player"]
        previous, window = comparison_weeks(weeks, week, n_weeks)
        if previous is not None:
            result.loc[rows, "prev_week"] = previous
            prev_values = weekly[weekly["week"] == previous].set_index("player")
            for column in METRIC_COLUMNS:
                result.loc[rows, f"{column}__prev"] = players.map(prev_values[column]).to_numpy()
        if window:
            in_window = indexed[indexed.index.get_level_values("week").isin(window)]
            by_player = in_window.groupby(level="player")
            counts = by_player.size()
            result.loc[rows, "mean_weeks"] = players.map(counts).fillna(0).astype(int).to_numpy()
            for column in METRIC_COLUMNS:
                result.loc[rows, f"{column}__mean"] = players.map(by_player[column].mean()).to_numpy()
    return result


def team_weekly(weekly: pd.DataFrame) -> pd.DataFrame:
    """Team view per microcycle: mean per player (only players with data that week)."""
    if weekly.empty:
        return pd.DataFrame(columns=["player", "week", *METRIC_COLUMNS])
    team = weekly.groupby("week").agg(
        **{column: (column, "mean") for column in METRIC_COLUMNS},
        players=("player", "nunique"),
        **({"exposed_players": ("exposure_days", lambda s: int((s > 0).sum()))}
           if "exposure_days" in weekly else {}),
        **({"speed_pct": ("speed_pct", "mean")} if "speed_pct" in weekly else {}),
    ).reset_index()
    team.insert(0, "player", "Equipo")
    return team


# --- traffic lights --------------------------------------------------------------

def ratio_pct(value: float, reference: float) -> float:
    """value / reference × 100 (NaN when there is no valid reference)."""
    if value is None or reference is None or pd.isna(value) or pd.isna(reference) or reference <= 0:
        return np.nan
    return float(value) / float(reference) * 100


def load_status(
    pct: float, green: tuple = CARGA_SEMAFORO_VERDE, yellow: tuple = CARGA_SEMAFORO_AMARILLO
) -> str:
    """🟢 / 🟡 / 🔴 for a load as % of its reference; ⚪ without reference."""
    if pct is None or pd.isna(pct):
        return "⚪"
    if green[0] <= pct <= green[1]:
        return "🟢"
    if yellow[0] <= pct <= yellow[1]:
        return "🟡"
    return "🔴"


def speed_status(
    pct_of_max: float, threshold: float = CARGA_VMAX_UMBRAL_PCT, yellow: float = CARGA_VMAX_AMARILLO_PCT
) -> str:
    """🟢 reached the exposure threshold, 🟡 close to it, 🔴 far from it."""
    if pct_of_max is None or pd.isna(pct_of_max):
        return "⚪"
    if pct_of_max >= threshold:
        return "🟢"
    if pct_of_max >= yellow:
        return "🟡"
    return "🔴"
