"""Build whole reports from the made-up house, each in its own process and folder."""
import json
import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import demo
import pytest

MAIN = demo.APP / "main.py"


def build(folder: Path) -> dict:
    env = {**os.environ, "SOLAR_SCORECARD_HOME": str(folder), "HTTPS_PROXY": "http://127.0.0.1:9"}     # no network
    r = subprocess.run([sys.executable, str(MAIN), "build"], env=env, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout[-500:] + r.stderr[-2000:]
    html = (folder / "dashboard" / "index.html").read_text(encoding="utf-8")
    assert "__DATA__" not in html
    return json.loads((folder / "dashboard" / "data.json").read_text(encoding="utf-8"))


def test_two_arrays_and_a_battery(tmp_path):
    demo.make(tmp_path, 40, 2)
    d = build(tmp_path)
    assert len(d["days"]) == 40 and d["meta"]["arrays"] == ["South", "West"]
    sizes = json.loads((tmp_path / "data" / "fit.json").read_text())["sizes"]
    assert sizes == pytest.approx(demo.SIZE[:2], rel=0.05)
    assert d["expected"]["spells"] == [] and d["expected"]["recent"]["behind"] == [False, False]
    assert set(d["payback"]["lines"]) == {"solar", "battery", "whole"}
    assert "DEMO000000" not in (tmp_path / "dashboard" / "index.html").read_text(encoding="utf-8")


def test_one_array_no_battery_nothing_optional(tmp_path):
    demo.make(tmp_path, 25, 1, form={"battery_kwh": "", "battery_cost": "", "solar_cost": "", "ceiling_kw": "", "place": None})
    d = build(tmp_path)
    assert d["expected"] is None and "missing" in d["payback"]
    assert all(r["clip"] is None and len(r["arrays"]) == 1 for r in d["days"])
    assert d["years"][-1]["savings"]["battery"] == 0


def test_solar_cost_only_has_one_payback_line(tmp_path):
    demo.make(tmp_path, 25, 2, form={"battery_cost": ""})
    d = build(tmp_path)
    assert set(d["payback"]["lines"]) == {"solar"}
    assert d["payback"]["cum_actual"] == pytest.approx(sum(r["savings"]["total"] for r in d["days"]), abs=0.05)
    assert d["payback"]["early"]["have"] == 25 and d["payback"]["payback_month"] is None        # one season isn't a year


def test_payback_after_a_year(tmp_path):
    demo.make(tmp_path, 370, 2)
    d = build(tmp_path)
    p = d["payback"]
    assert p["early"] is None and p["payback_month"] and p["irr_pct"] > 0
    year = [r["savings"] for r in d["days"][-364:]]
    assert p["lines"]["whole"]["annual_savings"] == pytest.approx(sum(r["total"] for r in year), rel=0.02)
    assert p["annual_savings"] + p["lines"]["battery"]["annual_savings"] == pytest.approx(p["lines"]["whole"]["annual_savings"], abs=0.1)


def test_a_failing_array_is_flagged_and_not_learned_as_normal(tmp_path):
    end = date.today() - timedelta(days=1)
    demo.make(tmp_path, 80, 3, weak=(1, end - timedelta(days=25), end, 0.5))
    d = build(tmp_path)
    spell = d["expected"]["spells"][-1]
    assert spell["name"] == "West" and spell["ongoing"] and 40 <= spell["pct"] <= 60
    assert abs((date.fromisoformat(spell["from"]) - (end - timedelta(days=25))).days) <= 4
    assert d["expected"]["recent"]["behind"] == [False, True, False]


def test_still_learning(tmp_path):
    demo.make(tmp_path, 8, 2)
    assert build(tmp_path)["expected"]["learning"]["have"] == 8


def test_no_data_yet(tmp_path):
    demo.make(tmp_path, 1, 2)
    for f in (tmp_path / "data" / "exports").glob("*"):
        f.unlink()
    assert build(tmp_path)["days"] == []


def test_grid_power_into_the_battery_is_not_house_load(tmp_path):
    storm = date.today() - timedelta(days=3)
    demo.make(tmp_path, 10, 2, storm=storm)
    days = {r["date"]: r for r in build(tmp_path)["days"]}
    day = days.pop(storm.isoformat())
    usual = sum(r["load"] for r in days.values()) / len(days)
    assert day["grid_charge"] > 5 and all(r["grid_charge"] == 0 for r in days.values())
    assert day["load"] == pytest.approx(usual, abs=3)
    assert day["balance"]["load_grid"] <= day["import"] - day["grid_charge"] + 0.2
    assert 0 <= day["self_suff_pct"] <= 100


def test_daily_totals_leave_out_grid_charging(tmp_path, monkeypatch):
    from scorecard import summarize
    csv = tmp_path / "daily.csv"
    csv.write_text("date,ePv1Day,ePv2Day,ePv3Day,eInvDay,eRecDay,eChgDay,eDisChgDay,eToGridDay,eToUserDay\n"
                   "2026-01-05,40,0,0,60,400,389,9,0,960\n", encoding="utf-8")      # tenths of a kWh
    monkeypatch.setattr(summarize, "DAILY_CSV", csv)
    day = summarize._daily_tier()["2026-01-05"]
    assert (day["load"], day["grid_charge"], day["import"], day["self_suff_pct"]) == (62.0, 40.0, 96.0, 0)
    assert day["balance"]["load_grid"] == 56.0


def test_daily_house_load_is_never_negative(tmp_path, monkeypatch):
    from scorecard import summarize
    csv = tmp_path / "daily.csv"
    csv.write_text("date,ePv1Day,ePv2Day,ePv3Day,eInvDay,eRecDay,eChgDay,eDisChgDay,eToGridDay,eToUserDay\n"
                   "2026-01-05,40,0,0,0,0,0,0,12,10\n", encoding="utf-8")
    monkeypatch.setattr(summarize, "DAILY_CSV", csv)
    assert summarize._daily_tier()["2026-01-05"]["load"] == 0
