from datetime import date

import pytest
from scorecard import settings as S

import demo

TODAY = date(2026, 6, 1)
FULL = {**demo.FORM, "start": "3/15/2024", "arrays": demo.ARRAYS[:2]}


def test_round_trip_is_stable():
    s, r = S.from_form(FULL, {}, {}, TODAY)
    s2, r2 = S.from_form(S.to_form(s, r), s, r, TODAY)
    assert (s2, r2) == (s, r)
    assert s["archive_start"] == "2024-03-15" and s["detail_start"] == "2024-06-01"
    assert [i["category"] for i in s["investments"]] == ["solar", "battery"]


def test_minimum_form():
    form = {"inverter": {"serial": "X"}, "start": "2026-01-01", "arrays": [{"name": ""}], "import_c": "12", "export_c": "0", "fixed_solar": "0"}
    s, r = S.from_form(form, {}, {}, TODAY)
    assert s["expected"]["arrays"] == [{"name": "Array 1", "azimuth": None, "tilt": None}] and "weather" not in s["expected"]
    assert s["investments"] == [] and s["battery_kwh"] == 0 and r["rates"][0]["fixed_gs"] == 0


def test_all_problems_are_reported_together():
    with pytest.raises(S.FormError) as e:
        S.from_form({"arrays": [{"name": "a", "direction": "up", "tilt": "200"}], "import_c": "x", "battery_cost": "5"}, {}, {}, TODAY)
    assert {p for p, _m in e.value.problems} == {"login", "system", "rates", "cost"}


def test_new_price_keeps_the_old_one_for_older_days():
    s, r = S.from_form(FULL, {}, {}, TODAY)
    _s, r2 = S.from_form({**S.to_form(s, r), "import_c": "17", "rates_from": "5/1/2026"}, s, r, TODAY)
    assert [(x["from"], x["import"]) for x in r2["rates"]] == [("2024-03-15", 0.152), ("2026-05-01", 0.17)]
    _s, r3 = S.from_form({**S.to_form(s, r2), "import_c": "16"}, s, r2, TODAY)          # same date: a correction
    assert [x["import"] for x in r3["rates"]] == [0.152, 0.16]
    with pytest.raises(S.FormError):
        S.from_form({**S.to_form(s, r2), "rates_from": "2025-01-01"}, s, r2, TODAY)


def test_hand_made_investments_survive_other_changes():
    s, r = S.from_form(FULL, {}, {}, TODAY)
    s["investments"] = [{"date": "2024-03-15", "category": "solar", "gross_cost": 40000, "federal_credit_pct": 30,
                         "allocation": {"solar": 30000, "battery": 10000}, "net_cost": 28000}]
    form = S.to_form(s, r)
    assert (form["solar_cost"], form["battery_cost"]) == ("21000", "7000")
    s2, _r = S.from_form({**form, "battery_kwh": "30"}, s, r, TODAY)
    assert s2["investments"] == s["investments"]


@pytest.mark.parametrize("text,deg", [("South", 180), ("southwest", 225), ("West (270°)", 270), ("97", 97), ("0", 0), ("97°", 97), ("400", None), ("up", None)])
def test_directions(text, deg):
    assert S.parse_direction(text) == deg


def test_dates_and_numbers():
    assert S.parse_date("6/5/2024") == S.parse_date("2024-06-05") == date(2024, 6, 5)
    assert S.parse_date("soon") is None
    assert S.parse_number("$24,500") == 24500 and S.parse_number("nan") is None and S.parse_number("") is None


def test_known_output_limits():
    assert S.output_kw("18KPV-12LV") == 12 and S.output_kw("FlexBOSS 21") == 16 and S.output_kw("6000XP") is None
