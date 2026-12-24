"""A made-up house for tests and for the pictures in the README. No real data, no network.

    python -I tests/demo.py <folder> [days] [arrays] [end-date]

Writes settings, invented weather and EG4-style .xls exports into <folder>. Then:
    set SOLAR_SCORECARD_HOME=<folder>   and   python -I app/main.py build
"""
from __future__ import annotations

import json
import math
import os
import random
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

APP = Path(__file__).resolve().parent.parent / "app"
TZ = "America/Denver"
ARRAYS = [{"name": "South", "direction": "South", "tilt": "27", "panel_kw": "8.8"},
          {"name": "West", "direction": "West", "tilt": "27", "panel_kw": "4.4"},
          {"name": "Garage", "direction": "135", "tilt": "18", "panel_kw": "3.5"}]
SIZE = (7.4, 3.7, 2.9)                       # kW per kW/m² of light, what the fit should find
FORM = {"inverter": {"serial": "DEMO000000", "model": "18KPV"}, "battery_kwh": "28.6", "ceiling_kw": "12",
        "place": {"label": "Demo town", "lat": 39.5, "lon": -105.0, "tz": TZ}, "import_c": "15.2", "export_c": "6.1",
        "fixed_solar": "18", "fixed_plain": "14", "tax_pct": "4", "solar_cost": "24500", "battery_cost": "9800",
        "cd_pct": "4"}


def weather_hours(first: date, last: date, rng: random.Random) -> dict[str, list]:
    from scorecard import sunmodel
    hours, cloud = {}, 0.3
    t = datetime(first.year, first.month, first.day)
    while t.date() <= last + timedelta(days=1):
        if t.hour == 7:                      # a new day's weather
            cloud = min(max(0.55 * cloud + rng.random() ** 1.8 * 0.75, 0), 1)
        z, _az = sunmodel.sun(t - timedelta(minutes=30), FORM["place"]["lat"], FORM["place"]["lon"], timezone.utc)
        ghi, dni, _dhi = sunmodel.irradiance(z)
        c = min(max(cloud + rng.uniform(-0.08, 0.08), 0), 1)
        g = ghi * (1 - 0.75 * c ** 2)
        b = dni * max(1 - 1.25 * c, 0)
        season = math.cos(2 * math.pi * (t.timetuple().tm_yday - 200) / 365)
        temp = 11 + 13 * season + 6 * math.cos(2 * math.pi * (t.hour - 21) / 24)
        d = (t - timedelta(hours=7)).date()
        snow = 0.06 if d.month in (12, 1, 2) and d.toordinal() // 4 % 5 == 0 else 0.0
        hours[t.isoformat(timespec="minutes")] = [round(g, 1), round(b, 1), round(max(g - b * math.cos(math.radians(z)), 0), 1),
                                                  round(temp, 1), snow]
        t += timedelta(hours=1)
    return hours


def simulate(first: date, last: date, n: int, hours: dict[str, list], form: dict, weak: tuple | None, rng: random.Random,
             storm: date | None = None):
    """Yield (day, rows) of 5-minute samples. `weak` = (array, from, to, factor); on `storm` the grid fills the battery."""
    from scorecard import expected
    tz, limit, cap = ZoneInfo(TZ), float(form["ceiling_kw"] or 99), float(form["battery_kwh"] or 0)
    s_sys = json.loads((Path(os.environ["SOLAR_SCORECARD_HOME"]) / "config" / "system.json").read_text(encoding="utf-8"))
    cfg = {**s_sys["expected"], "arrays": [{**a, "kw_per_kwm2": SIZE[k]} for k, a in enumerate(s_sys["expected"]["arrays"])]}
    lat, lon = cfg["weather"]["lat"], cfg["weather"]["lon"]
    kw = {}
    for text, row in hours.items():
        kw[text] = expected.hour_kw(datetime.fromisoformat(text).replace(tzinfo=timezone.utc), row, cfg, lat, lon)
    soc, life = 0.6 * cap, [0.0] * 9
    d = first
    while d <= last:
        day_noise, rows, tot = rng.gauss(1, 0.04), [], [0.0] * 9
        for m in range(2, 1440, 5):
            t = datetime(d.year, d.month, d.day) + timedelta(minutes=m)
            u = t.replace(tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
            a = u.replace(minute=0)
            f, k0, k1 = ((u - a).seconds / 3600), a.isoformat(timespec="minutes"), (a + timedelta(hours=1)).isoformat(timespec="minutes")
            # an hour's value belongs to its middle, half an hour before its stamp
            f += 0.5
            if f >= 1:
                k0, k1, f = k1, (a + timedelta(hours=2)).isoformat(timespec="minutes"), f - 1
            pv = [max(x + (y - x) * f, 0) * day_noise for x, y in zip(kw.get(k0, [0] * n), kw.get(k1, [0] * n))]
            if hours.get(k0, [0] * 5)[4]:
                pv = [x * 0.35 for x in pv]
            if weak and weak[1] <= d <= weak[2]:
                pv[weak[0]] *= weak[3]
            h = m / 60
            load = 0.55 + 0.9 * math.exp(-(h - 7.5) ** 2 / 2) + 1.9 * math.exp(-(h - 18.7) ** 2 / 5) + rng.random() * 0.4
            if d.month in (6, 7, 8) and 13 < h < 21:
                load += 1.8
            total = sum(pv)
            if total * 0.96 > limit + 6:                          # AC limit plus what the battery can take
                pv = [x * (limit + 6) / 0.96 / total for x in pv]
                total = sum(pv)
            surplus = total * 0.96 - load
            ch = dis = 0.0
            if cap and surplus > 0:
                ch = min(surplus, 8, (cap - soc) * 12)
            elif cap:
                dis = min(-surplus, 8, max(soc - 0.2 * cap, 0) * 12)
            ac = total * 0.96 - ch + dis
            if ac > limit:                                        # clipped
                pv = [x * (1 - (ac - limit) / 0.96 / total) for x in pv]
                ac = limit
            rec = 0.0
            if d == storm and 1 <= h < 5:                         # charging from the grid, which also carries the house
                rec, ch, dis, ac = min(6, max(cap - soc, 0) * 12), 0.0, 0.0, 0.0
            exp, imp = max(ac - load, 0), max(load - ac, 0) + rec
            ch += rec
            soc = min(max(soc + (ch * 0.96 - dis / 0.96) / 12, 0), cap or 0)
            for i, v in enumerate([*(pv + [0, 0, 0])[:3], ac, ch, dis, exp, imp, rec]):
                tot[i] += v / 12
                life[i] += v / 12
            p = (pv + [0, 0, 0])[:3]
            volts = 243 + exp * 0.55 + rng.uniform(-0.8, 0.8)
            code = "0x8" if d.day == 14 and d.month in (3, 4) and 600 < m < 620 else "0x0"
            row = {"Serial number": "DEMO000000", "Time": t.strftime("%m/%d/%Y %H:%M:%S"), "Status": "PV&Battery Grid on",
                   **{f"vpv{i + 1}": str(round(390 - 20 * i + rng.uniform(-6, 6), 1)) if p[i] > 0.02 else "0" for i in range(3)},
                   "vBat(V)": str(round(51 + 3 * (soc / cap if cap else 0), 1)), "SOC(%)": f"{round(soc / cap * 100) if cap else 0}%",
                   **{f"ppv{i + 1}": round(p[i] * 1000) for i in range(3)}, "pCharge": round(ch * 1000), "pDisCharge": round(dis * 1000),
                   "vacr": str(round(volts, 1)), "fac": "60.0", "pinv": round(ac * 1000), "prec": round(rec * 1000), "pf": "1", "vepsr": str(round(volts, 1)),
                   "feps": "60.0", "peps": 0, "seps": 0, "pToGrid": round(exp * 1000), "pToUser": round(imp * 1000), "pLoad": str(round(load * 1000))}
            names = ("ePv1", "ePv2", "ePv3", "eInv", "eChg", "eDisChg", "eToGrid", "eToUser", "eRec")
            row |= {f"{x}Day": str(round(v, 1)) for x, v in zip(names, tot)} | {f"{x}All": str(round(v + 5000, 1)) for x, v in zip(names, life)}
            row |= {"faultCode": "0x0", "warningCode": code, "tinner": 38.0, "tradiator1": round(32 + ac * 1.8, 1), "tradiator2": round(31 + ac * 1.8, 1),
                    "tBat": 21.0, "maxChgCurr": "400", "maxDischgCurr": "400", "MaxCellVoltage": "3.332", "MinCellVoltage": "3.325",
                    "MaxCellTemp": "23", "MinCellTemp": "21", "SOH": "99%"}
            rows.append(row)
        yield d, rows
        d += timedelta(days=1)


def make(folder: Path, days: int = 40, n: int = 2, end: date | None = None, form: dict | None = None,
         weak: tuple | None = None, seed: int = 7, storm: date | None = None) -> dict:
    import xlwt
    os.environ["SOLAR_SCORECARD_HOME"] = str(folder)
    if str(APP) not in sys.path:
        sys.path.insert(0, str(APP))
    from scorecard import settings
    end = end or date.today() - timedelta(days=1)
    first, rng = end - timedelta(days=days - 1), random.Random(seed)
    full = {**FORM, "start": first.isoformat(), "arrays": ARRAYS[:n], **(form or {})}
    system, rates = settings.from_form(full, {}, {})
    settings.write_json(folder / "config" / "system.json", system, indent=2)
    settings.write_json(folder / "config" / "rates.json", rates, indent=2)
    hours = weather_hours(first - timedelta(days=1), date.today() + timedelta(days=1), rng)
    w = system["expected"].get("weather") or {"lat": 0, "lon": 0, "models": []}
    settings.write_json(folder / "data" / "weather.json", {
        "key": [w["lat"], w["lon"], sorted(w["models"])], "from": first.isoformat(), "fetched": datetime.now().isoformat(timespec="seconds"),
        "through": (date.today() + timedelta(days=2)).isoformat(), "hours": hours})
    if "weather" not in system["expected"]:        # simulate() still needs somewhere for the sun to shine
        sim = json.loads(json.dumps(system))
        sim["expected"].update(weather={"lat": FORM["place"]["lat"], "lon": FORM["place"]["lon"], "models": []}, tz=TZ)
        settings.write_json(folder / "config" / "system.json", sim)
    exports = folder / "data" / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    chunk: list = []

    def flush() -> None:
        if not chunk:
            return
        book = xlwt.Workbook()
        for d, rows in chunk:
            ws = book.add_sheet(d.isoformat())
            for c, h in enumerate(rows[0]):
                ws.write(0, c, h)
                for r, row in enumerate(rows, 1):
                    ws.write(r, c, row[h])
        book.save(str(exports / f"export-{chunk[0][0]}_to_{chunk[-1][0]}.xls"))
        chunk.clear()
    for item in simulate(first, end, n, hours, full, weak, rng, storm):
        chunk.append(item)
        if len(chunk) == 10:
            flush()
    flush()
    settings.write_json(folder / "config" / "system.json", system, indent=2)
    return system


if __name__ == "__main__":
    a = sys.argv[1:]
    make(Path(a[0]).resolve(), int(a[1]) if len(a) > 1 else 40, int(a[2]) if len(a) > 2 else 2,
         date.fromisoformat(a[3]) if len(a) > 3 else None)
    print("Done.")
