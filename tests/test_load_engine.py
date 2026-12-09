"""Microcycle load rules of 'Análisis de la carga' (no Drive, no Streamlit).

Run from the project folder with:  python -m unittest discover tests
"""

import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils import load_engine as le  # noqa: E402


def row(player, day, session="Intensiva", task="Total", **values):
    base = {
        "player": player, "position": "Defensa", "date": day, "session": session, "task": task,
        "time": 90.0, "total_distance": 5000.0, "hsr": 300.0, "distance_vrange5": 250.0,
        "distance_vrange6": 75.0, "sprints": 5.0, "hmld": 900.0, "max_speed": 28.0,
    }
    base.update(values)
    return base


def build(rows, match_dates=()):
    df = pd.DataFrame(rows)
    match_index = df.index[df["date"].isin(match_dates)]
    return le.daily_loads(df, match_index)


def weeks_of(days_per_week, start="2026-08-31", player="Joel", **values):
    """Rows for consecutive weeks: Monday..(n-1) as training, last day as match."""
    rows, matches = [], []
    for offset, (n_days, distance) in enumerate(days_per_week):
        monday = pd.Timestamp(start) + pd.Timedelta(weeks=offset)
        for day in range(n_days):
            date = (monday + pd.Timedelta(days=day)).strftime("%Y-%m-%d")
            rows.append(row(player, date, total_distance=distance, **values))
        if n_days:
            matches.append(rows[-1]["date"])
    return rows, matches


class LabelTests(unittest.TestCase):
    def test_microcycle_runs_monday_to_sunday(self):
        weeks = le.week_start(pd.Series(["2026-09-14", "2026-09-20", "2026-09-21"]))
        self.assertEqual([w.strftime("%d/%m") for w in weeks], ["14/09", "14/09", "21/09"])

    def test_session_names_are_shortened(self):
        self.assertEqual(le.session_name("S24 pretemporada Històrics"), "Amistoso Històrics")
        self.assertEqual(le.session_name("S31 pre temporada CE Manresa"), "Amistoso CE Manresa")
        self.assertEqual(le.session_name("Sesión de entrenamiento"), "Entrenamiento")
        self.assertEqual(le.session_name("J4 REAL MURCIA"), "J4 REAL MURCIA")

    def test_range_label_across_months(self):
        self.assertEqual(le.week_range_label(pd.Timestamp("2026-08-31")), "31/08–06/09")
        self.assertEqual(le.week_range_label(pd.Timestamp("2026-09-14")), "14–20/09")


class DailyLoadTests(unittest.TestCase):
    def test_total_row_is_used_and_partials_dropped(self):
        daily = build([
            row("Joel", "2026-09-19", "J4", "1ª parte", total_distance=4000),
            row("Joel", "2026-09-19", "J4", "2ª parte", total_distance=5000),
            row("Joel", "2026-09-19", "J4", "Total", total_distance=9000, max_speed=31.0),
        ], match_dates=["2026-09-19"])
        self.assertEqual(len(daily), 1)
        self.assertEqual(daily.loc[0, "total_distance"], 9000)
        self.assertTrue(daily.loc[0, "is_match"])

    def test_two_sessions_on_one_day_add_up_and_speed_takes_the_max(self):
        daily = build([
            row("Joel", "2026-09-15", "Mañana", total_distance=3000, max_speed=27.0),
            row("Joel", "2026-09-15", "Tarde", total_distance=2000, max_speed=30.0),
        ])
        self.assertEqual(daily.loc[0, "total_distance"], 5000)
        self.assertEqual(daily.loc[0, "max_speed"], 30.0)
        self.assertEqual(daily.loc[0, "session"], "Mañana + Tarde")

    def test_broken_hsr_day_is_estimated_from_speed_bands(self):
        daily = build([
            row("Joel", "2026-09-15", hsr=180.0, distance_vrange5=150.0, distance_vrange6=50.0),
            row("Joel", "2026-10-19", hsr=0.0, distance_vrange5=300.0, distance_vrange6=100.0),
        ])
        fixed, factor, broken = le.fix_hsr(daily)
        self.assertAlmostEqual(factor, 0.9)
        self.assertEqual(broken, [pd.Timestamp("2026-10-19")])
        by_day = fixed.set_index(fixed["date"].dt.strftime("%m-%d"))
        self.assertAlmostEqual(by_day.loc["10-19", "hsr"], 360.0)
        self.assertTrue(by_day.loc["10-19", "hsr_estimated"])
        self.assertEqual(by_day.loc["09-15", "hsr"], 180.0)
        self.assertFalse(by_day.loc["09-15", "hsr_estimated"])


class WeekTests(unittest.TestCase):
    def test_completeness_and_match_label(self):
        rows, matches = weeks_of([(5, 6000), (2, 6000)])
        daily = build(rows, matches)
        weeks = le.team_weeks(daily, min_days=4)
        self.assertEqual(weeks["complete"].tolist(), [True, False])
        self.assertEqual(weeks.loc[0, "training_days"], 4)
        self.assertEqual(weeks.loc[0, "match_days"], 1)
        self.assertEqual(weeks.loc[0, "label"], "31/08–06/09 · Intensiva")

    def test_weekly_sum_peak_day_and_exposure_days(self):
        rows = [
            row("Joel", "2026-09-14", total_distance=4000, max_speed=29.0),
            row("Joel", "2026-09-15", total_distance=7000, max_speed=31.5),
            row("Joel", "2026-09-19", "J4", total_distance=9500, max_speed=30.0),
            row("Joel", "2026-09-01", total_distance=1000, max_speed=32.0),
        ]
        daily = build(rows, ["2026-09-19"])
        daily = le.add_speed_exposure(daily, le.speed_references(daily))  # max = 32.0
        weekly = le.weekly_loads(daily).set_index("week").loc[pd.Timestamp("2026-09-14")]
        self.assertEqual(weekly["total_distance"], 20500)
        self.assertEqual(weekly["total_distance__peak"], 9500)
        self.assertEqual(weekly["total_distance__peak_date"], pd.Timestamp("2026-09-19"))
        self.assertEqual(weekly["max_speed"], 31.5)
        # 29.0 / 32 = 90.6% (no), 31.5 / 32 = 98.4% (yes), 30.0 / 32 = 93.8% (yes)
        self.assertEqual(weekly["exposure_days"], 2)
        self.assertEqual(weekly["match_days"], 1)
        self.assertEqual(weekly["training_days"], 2)

    def test_manual_speed_reference_replaces_the_recorded_one(self):
        daily = build([row("Joel", "2026-09-14", max_speed=30.0)])
        references = le.speed_references(daily, {"Joel": 33.0, "Nuevo": 31.0}).set_index("player")
        self.assertEqual(references.loc["Joel", "reference"], 33.0)
        self.assertIn("Manual", references.loc["Joel", "origin"])
        self.assertEqual(references.loc["Nuevo", "reference"], 31.0)


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        # 6 weeks of 5 days; the 3rd week only has 2 days (incomplete).
        days = [(5, 6000), (5, 7000), (2, 3000), (5, 8000), (5, 9000), (5, 10000)]
        rows, matches = weeks_of(days)
        daily = build(rows, matches)
        self.weeks = le.team_weeks(daily, min_days=4)
        self.weekly = le.add_comparisons(le.weekly_loads(daily), self.weeks, n_weeks=4)
        self.mondays = list(self.weeks["week"])

    def get(self, index):
        return self.weekly.set_index("week").loc[self.mondays[index]]

    def test_mean_uses_previous_complete_weeks_only(self):
        last = self.get(5)  # previous complete: 30000, 35000, 40000, 45000 (incomplete week skipped)
        self.assertEqual(last["total_distance"], 50000)
        self.assertEqual(last["total_distance__mean"], np.mean([30000, 35000, 40000, 45000]))
        self.assertEqual(last["mean_weeks"], 4)

    def test_previous_microcycle_skips_incomplete_weeks(self):
        fourth = self.get(3)
        self.assertEqual(fourth["prev_week"], self.mondays[1])
        self.assertEqual(fourth["total_distance__prev"], 35000)

    def test_first_week_has_no_reference(self):
        first = self.get(0)
        self.assertTrue(np.isnan(first["total_distance__mean"]))
        self.assertEqual(first["mean_weeks"], 0)

    def test_weeks_without_player_data_are_not_counted_as_zero(self):
        rows, matches = weeks_of([(5, 6000), (5, 6000), (5, 6000)], player="Joel")
        other, _ = weeks_of([(5, 6000), (0, 0), (5, 6000)], player="Lesionado")
        daily = build(rows + other, matches)
        weeks = le.team_weeks(daily, min_days=4)
        weekly = le.add_comparisons(le.weekly_loads(daily), weeks)
        injured = weekly[(weekly["player"] == "Lesionado") & (weekly["week"] == weeks["week"].iloc[2])]
        self.assertEqual(injured["mean_weeks"].iloc[0], 1)
        self.assertEqual(injured["total_distance__mean"].iloc[0], 30000)

    def test_team_view_is_the_mean_per_player(self):
        rows, matches = weeks_of([(5, 6000)], player="A")
        other, _ = weeks_of([(5, 4000)], player="B")
        team = le.team_weekly(le.weekly_loads(build(rows + other, matches)))
        self.assertEqual(team.loc[0, "total_distance"], 25000)
        self.assertEqual(team.loc[0, "players"], 2)


class StatusTests(unittest.TestCase):
    def test_load_bands(self):
        self.assertEqual(le.load_status(100), "🟢")
        self.assertEqual(le.load_status(115), "🟢")
        self.assertEqual(le.load_status(80), "🟡")
        self.assertEqual(le.load_status(125), "🟡")
        self.assertEqual(le.load_status(60), "🔴")
        self.assertEqual(le.load_status(140), "🔴")
        self.assertEqual(le.load_status(np.nan), "⚪")

    def test_speed_bands(self):
        self.assertEqual(le.speed_status(95), "🟢")
        self.assertEqual(le.speed_status(88), "🟡")
        self.assertEqual(le.speed_status(80), "🔴")

    def test_ratio_without_reference_is_nan(self):
        self.assertTrue(np.isnan(le.ratio_pct(100, 0)))
        self.assertEqual(le.ratio_pct(50, 200), 25)


if __name__ == "__main__":
    unittest.main()
