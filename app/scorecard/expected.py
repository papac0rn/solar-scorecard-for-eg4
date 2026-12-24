"""Expected solar per array and day, from the real sunshine that day, and a watch for an array that falls behind.

Sunshine is the average of a few weather models from Open-Meteo (free for non-commercial use, no account) at the
rounded location in system.json; nothing else is sent. Each hour's direct and diffuse light is turned onto each
array's tilt and direction, corrected for panel temperature, and multiplied by the array's size.

The size (`kw_per_kwm2`) is learned from the archive itself, so nobody has to know their exact losses. A long stretch
where an array ran well under its own best is left out of the fit, so a past fault doesn't become "normal". An array
that has been weak since day one can't be told apart from a small one that way; the panel sizes typed in setup are
compared for that.

Actual output counts what clipping cost, so a day held at the inverter limit isn't called low. One day can be 10-20 %
out because the weather models are; a week is much closer. That is why arrays are judged over 7 days and against each
other: a weather error hits every array alike. Days with snow on the ground count in the totals but are never used to
judge an array.
"""
from __future__ import annotations

import json
import math
import ssl
import statistics
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from . import sunmodel
from .common import DATA, fingerprint, log_line, read_json, system, write_json

WEATHER = DATA / "weather.json"          # cache: it can be downloaded again
FIT = DATA / "fit.json"                  # the learned array sizes
API = "https://historical-forecast-api.open-meteo.com/v1/forecast"
FIELDS = ("shortwave_radiation", "direct_normal_irradiance", "diffuse_radiation", "temperature_2m", "snow_depth")
REFETCH_DAYS = 3                         # recent days are still being revised
CHUNK_DAYS = 120
UTC = timezone.utc
MINUTES = (5, 15, 25, 35, 45, 55)
SNOW_M = 0.02
WINDOW = 7                               # usable days judged together
WINDOW_SPAN = 14                         # ... taken from at most this many calendar days
MIN_WINDOW_DAYS = 5
MIN_WINDOW_KWH = 20
BEHIND = 0.75                            # against the others; low winter sun alone takes an east or west array to about 0.85
MIN_FLAG_DAYS = 3
MIN_FIT_DAYS = 20                        # usable days before the array sizes can be learned
REFIT_EVERY = 14                         # ... and how many more before they are looked at again, during the first year
FIT_WINDOW = 15
INVERTER_EFF = 0.958
MODELS = ("ecmwf_ifs", "ukmo_global_deterministic_10km")
US_MODEL = "ncep_nbm_conus"              # covers the lower 48 only

Progress = Callable[[str], None]


def models_for(lat: float, lon: float) -> list[str]:
    return [*MODELS, US_MODEL] if 24.5 <= lat <= 49.5 and -125 <= lon <= -66.5 else list(MODELS)


def geometry() -> dict[str, Any] | None:
    """The `expected` settings when the location and every array's tilt and direction are known."""
    c = system().get("expected") or {}
    arrays = c.get("arrays") or []
    if not c.get("weather") or not arrays or any(a.get("tilt") is None or a.get("azimuth") is None for a in arrays):
        return None
    return c


def _fit_key(c: dict[str, Any]) -> str:
    w = c["weather"]
    return fingerprint([w["lat"], w["lon"]], c.get("iam"), [[a["tilt"], a["azimuth"]] for a in c["arrays"]])


def config() -> dict[str, Any] | None:
    """The settings with each array's size filled in: from system.json if set there, else learned. None until known."""
    c = geometry()
    if not c:
        return None
    if all(a.get("kw_per_kwm2") for a in c["arrays"]):
        return c
    fit = read_json(FIT, {})
    if fit.get("key") != _fit_key(c) or not fit.get("sizes"):
        return None
    return {**c, "arrays": [{**a, "kw_per_kwm2": k} for a, k in zip(c["arrays"], fit["sizes"])]}


def clip_model() -> dict[str, Any] | None:
    """What sunmodel.py needs to estimate clipping losses."""
    own = (system().get("clipping") or {}).get("model")
    if own:
        return own
    c = config()
    return c and {"lat": c["weather"]["lat"], "lon": c["weather"]["lon"], "tz": c["tz"], "inverter_eff": INVERTER_EFF,
                  "arrays": [{k: a[k] for k in ("tilt", "azimuth", "kw_per_kwm2")} for a in c["arrays"]]}


# Weather


def _tls() -> ssl.SSLContext:
    """Certificate checks against certifi's list: Windows' own store can offer Python an expired root."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _get(cfg: dict[str, Any], start: date, end: date) -> dict[str, list]:
    w = cfg["weather"]
    q = {"latitude": round(float(w["lat"]), 1), "longitude": round(float(w["lon"]), 1), "timezone": "GMT",
         "start_date": start.isoformat(), "end_date": end.isoformat(), "hourly": ",".join(FIELDS),
         "models": ",".join(w["models"])}
    req = urllib.request.Request(API + "?" + urllib.parse.urlencode(q, safe=","), headers={"User-Agent": "solar-scorecard-for-eg4"})
    with urllib.request.urlopen(req, timeout=60, context=_tls()) as r:
        hourly = json.loads(r.read().decode("utf-8"))["hourly"]
    out = {}
    for i, t in enumerate(hourly["time"]):
        row = []
        for f in FIELDS:
            vals = [v[i] for k, v in hourly.items() if k.startswith(f) and v[i] is not None]
            # Snow: one model without snow data must not hide it
            row.append(None if not vals else round(max(vals) if f == "snow_depth" else statistics.fmean(vals), 3))
        if None not in row[:4]:
            out[t] = row
    return out


def weather(first: date, last: date, progress: Progress) -> dict[str, list]:
    """Hourly sunshine from the cache, topped up from Open-Meteo. A failed download keeps what is there."""
    cfg = geometry()
    w = cfg["weather"]
    key = [round(float(w["lat"]), 1), round(float(w["lon"]), 1), sorted(w["models"])]
    cache = read_json(WEATHER, {})
    if cache.get("key") != key:
        cache = {"key": key, "from": None, "through": None, "hours": {}}
    hours = cache["hours"]
    # An evening in the US is the next day in GMT, so one more day is needed (never past today)
    last = min(last + timedelta(days=1), datetime.now(UTC).date())
    start = first
    if cache["from"] and cache["from"] <= first.isoformat():
        start = max(first, date.fromisoformat(cache["through"]) - timedelta(days=REFETCH_DAYS))
    today = date.today().isoformat()
    if cache.get("fetched", "")[:10] == today and cache["through"] and cache["through"] >= last.isoformat() and start > first:
        return hours
    try:
        a = start
        while a <= last:
            b = min(a + timedelta(days=CHUNK_DAYS - 1), last)
            progress(f"Sunshine history {a:%b %Y}")
            hours.update(_get(cfg, a, b))
            a = b + timedelta(days=1)
        cache.update({"from": min(cache["from"] or first.isoformat(), first.isoformat()), "through": last.isoformat(),
                      "fetched": datetime.now().isoformat(timespec="seconds")})
        write_json(WEATHER, cache)
    except Exception as err:  # noqa: BLE001 - the report is still useful without it
        log_line(f"sunshine history not updated: {type(err).__name__}")
    return hours


# Expected output


def hour_kw(end: datetime, row: list, cfg: dict[str, Any], lat: float, lon: float) -> list[float]:
    """Expected DC kW per array over the hour ending at `end` (UTC); Open-Meteo gives means over that hour."""
    ghi, dni, dhi, temp = row[:4]
    arrays = cfg["arrays"]
    if ghi <= 0:
        return [0.0] * len(arrays)
    b0 = float(cfg.get("iam", 0.05))
    beam = [0.0] * len(arrays)
    up = 0
    for m in MINUTES:
        z, az = sunmodel.sun((end - timedelta(minutes=60 - m)).replace(tzinfo=None), lat, lon, UTC)
        if z >= 88:
            continue
        up += 1
        zr = math.radians(z)
        for k, a in enumerate(arrays):
            tr = math.radians(a["tilt"])
            c = math.cos(zr) * math.cos(tr) + math.sin(zr) * math.sin(tr) * math.cos(math.radians(az - a["azimuth"]))
            if c > 0.05:
                beam[k] += c * max(0.0, 1 - b0 * (1 / c - 1))   # glass reflects more at a low angle
    out = []
    for k, a in enumerate(arrays):
        ct = math.cos(math.radians(a["tilt"]))
        poa = (dni * beam[k] / max(up, 1) + dhi * (1 + ct) / 2 + ghi * sunmodel.ALBEDO * (1 - ct) / 2) / 1000
        out.append(a["kw_per_kwm2"] * poa * (1 - 0.004 * (temp + 25 * poa - 25)))
    return out


def daily(hours: dict[str, list], cfg: dict[str, Any], first: date, last: date) -> dict[str, dict[str, Any]]:
    """{day: {'arrays': kWh per array, 'hours': n, 'snow': m}} in the inverter's local days."""
    tz = ZoneInfo(cfg.get("tz", "America/New_York"))
    loc = cfg["weather"]
    out: dict[str, dict[str, Any]] = defaultdict(lambda: {"arrays": [0.0] * len(cfg["arrays"]), "hours": 0, "snow": 0.0})
    for t, row in hours.items():
        end = datetime.fromisoformat(t).replace(tzinfo=UTC)
        d = (end - timedelta(minutes=30)).astimezone(tz).date()
        if not first <= d <= last:
            continue
        rec = out[d.isoformat()]
        rec["hours"] += 1
        if row[4] is not None:
            rec["snow"] = max(rec["snow"], row[4])
        for k, v in enumerate(hour_kw(end, row, cfg, float(loc["lat"]), float(loc["lon"]))):
            rec["arrays"][k] += v
    return out


def _pct(a: float, e: float) -> float | None:
    return round(a / e * 100) if e > 0 else None


def _eff() -> float:
    return float(((system().get("clipping") or {}).get("model") or {}).get("inverter_eff", INVERTER_EFF))


def _could(r: dict[str, Any], n: int) -> list[float]:
    """What the panels offered that day: what they made plus what clipping cost."""
    act = r["arrays"][:n]
    clipped, pv = ((r.get("clip") or {}).get("lost_kwh") or 0) / _eff(), sum(act)
    return [a + (clipped * a / pv if pv else 0) for a in act]


def _complete(r: dict[str, Any]) -> bool:
    return not r.get("partial") and (r.get("completeness_pct") is None or r["completeness_pct"] >= 95)


def fit_sizes(days: list[tuple[list[float], list[float]]]) -> list[float] | None:
    """Array sizes from (model at size 1, actual) per usable day, in date order. Stretches under 75 % of an array's own
    good level are left out first, then the rest is fitted by least squares (sunny days weigh most)."""
    if len(days) < MIN_FIT_DAYS:
        return None
    out = []
    for k in range(len(days[0][0])):
        n = len(days)
        ratio = []
        for i in range(n - FIT_WINDOW + 1):
            win = days[i:i + FIT_WINDOW]
            e = sum(x[0][k] for x in win)
            ratio.append(sum(x[1][k] for x in win) / e if e > 0 else 0)
        good = sorted(ratio)[int(0.9 * (len(ratio) - 1))]
        keep = {j for i, r in enumerate(ratio) if r >= BEHIND * good for j in range(i, i + FIT_WINDOW)}
        num = sum(days[j][0][k] * days[j][1][k] for j in keep)
        den = sum(days[j][0][k] ** 2 for j in keep)
        if den <= 0 or num <= 0:
            return None
        out.append(round(num / den, 3))
    return out


def update_fit(summaries: dict[str, dict[str, Any]], progress: Progress | None = None) -> bool:
    """Learn the array sizes, or look at them again as the first year fills in. True when they changed."""
    c = geometry()
    if not c or not summaries or all(a.get("kw_per_kwm2") for a in c["arrays"]):
        return False
    key, fit = _fit_key(c), read_json(FIT, {})
    if fit.get("key") != key:
        fit = {}
    if fit.get("final"):
        return False
    n = len(c["arrays"])
    rows = [r for _d, r in sorted(summaries.items()) if _complete(r) and len(r.get("arrays") or []) >= n and r["pv"] > 0]
    if len(rows) < MIN_FIT_DAYS or (fit and len(rows) < fit["days"] + REFIT_EVERY):
        return False
    first, last = date.fromisoformat(min(summaries)), date.fromisoformat(max(summaries))   # the same span add() needs
    unit = {**c, "arrays": [{**a, "kw_per_kwm2": 1.0} for a in c["arrays"]]}
    model = daily(weather(first, last, progress or (lambda _m: None)), unit, first, last)
    days = []
    for r in rows:
        x, could = model.get(r["date"]), _could(r, n)
        if x and x["hours"] >= 23 and x["snow"] < SNOW_M and sum(could) < 1.05 * r["pv"]:
            days.append((x["arrays"], could))
    sizes = fit_sizes(days)
    if not sizes:
        return False
    old = fit.get("sizes")
    changed = not old or any(abs(a / b - 1) > 0.03 for a, b in zip(sizes, old))
    write_json(FIT, {"key": key, "sizes": sizes if changed else old, "days": len(rows), "used": len(days),
                     "date": date.today().isoformat(), "final": (last - first).days >= 365})
    return changed


def _hints(cfg: dict[str, Any]) -> list[str]:
    """Arrays that make much less per kW of panels than the others: weak from the start, so the fit can't show it."""
    per = [a["kw_per_kwm2"] / a["panel_kw"] if a.get("panel_kw") else None for a in cfg["arrays"]]
    out = []
    for k, v in enumerate(per):
        others = [x for j, x in enumerate(per) if j != k and x]
        if v and others and v < 0.7 * statistics.median(others):
            out.append(f"{cfg['arrays'][k]['name']} makes about {round(v / statistics.median(others) * 100)} % of what the "
                       "others make for its panel size. If the size in Settings is right, check it for shade or a string "
                       "that isn't connected.")
    return out


def add(rows: list[dict[str, Any]], progress: Progress | None = None) -> dict[str, Any] | None:
    """Put `expected` on each day row and return the watch: recent performance per array and past low spells."""
    geo, cfg = geometry(), config()
    if not geo or not rows:
        return None
    if not cfg:
        have = sum(1 for r in rows if _complete(r))
        return {"learning": {"have": have, "need": MIN_FIT_DAYS}}
    first, last = date.fromisoformat(rows[0]["date"]), date.fromisoformat(rows[-1]["date"])
    days = daily(weather(first, last, progress or (lambda _m: None)), cfg, first, last)
    n = len(cfg["arrays"])
    usable = []
    for r in rows:
        x = days.get(r["date"])
        if not x or x["hours"] < 23 or len(r.get("arrays") or []) < n:
            continue
        exp, could = x["arrays"], _could(r, n)
        snow = x["snow"] >= SNOW_M
        judged = _complete(r)
        r["expected"] = {"kwh": round(sum(exp), 1), "arrays": [round(v, 1) for v in exp],
                         "could": round(sum(could), 1), "could_arrays": [round(v, 1) for v in could],
                         "pct": _pct(sum(could), sum(exp)) if judged else None, "snow": snow,
                         "judged": judged and not snow}
        if judged and not snow:
            usable.append((date.fromisoformat(r["date"]), exp, could))
    if not usable:
        return None
    names = [a["name"] for a in cfg["arrays"]]
    watch = _watch(usable, names)
    for s in watch["spells"]:       # an optional explanation from system.json, matched by array and date
        late = (date.fromisoformat(s["to"]) + timedelta(days=WINDOW)).isoformat()
        s["note"] = next((x["text"] for x in cfg.get("spell_notes", [])
                          if x["array"] == s["name"] and s["from"] <= x["date"] <= late), None)
    return {"arrays": names, "window_days": WINDOW, "source": "Open-Meteo", "hints": _hints(cfg), **watch}


def _relative(perf: list[float], k: int) -> float:
    """Array k against the others, so a wrong weather day cancels out."""
    others = [p for j, p in enumerate(perf) if j != k]
    ref = statistics.median(others) if others else 0
    return perf[k] / ref if ref > 0 else 1.0


def _watch(usable: list[tuple[date, list[float], list[float]]], names: list[str]) -> dict[str, Any]:
    n = len(names)
    low: dict[int, list[int]] = defaultdict(list)      # array -> indexes of days whose 7-day window is behind
    perf_now = rel_now = None
    window_from = None
    for i, (d, _e, _c) in enumerate(usable):
        win = [j for j in range(max(0, i - WINDOW + 1), i + 1) if (d - usable[j][0]).days < WINDOW_SPAN]
        e = [sum(usable[j][1][k] for j in win) for k in range(n)]
        c = [sum(usable[j][2][k] for j in win) for k in range(n)]
        if len(win) < MIN_WINDOW_DAYS or min(e) < MIN_WINDOW_KWH:
            continue
        perf = [c[k] / e[k] for k in range(n)]
        rel = [_relative(perf, k) for k in range(n)]
        perf_now, rel_now, window_from = perf, rel, usable[win[0]][0]
        if n > 1:
            for k in range(n):
                if rel[k] < BEHIND:
                    low[k].append(i)

    def day_rel(j: int, k: int) -> float:
        _d, e, c = usable[j]
        return _relative([c[m] / e[m] if e[m] > 0 else 0 for m in range(n)], k)

    spells = []
    for k, idx in low.items():
        runs: list[list[int]] = []
        for i in idx:
            if runs and i - runs[-1][-1] <= WINDOW:
                runs[-1].append(i)
            else:
                runs.append([i])
        for run in runs:
            if len(run) < MIN_FLAG_DAYS:
                continue
            # The window trails the change, so the ends come from the low days themselves
            span = [j for j in range(max(0, run[0] - WINDOW + 1), run[-1] + 1) if day_rel(j, k) < (1 + BEHIND) / 2]
            if not span:
                continue
            seg = range(span[0], span[-1] + 1)
            e, c = sum(usable[j][1][k] for j in seg), sum(usable[j][2][k] for j in seg)
            others = [m for m in range(n) if m != k]
            ref = statistics.median(sum(usable[j][2][m] for j in seg) / max(sum(usable[j][1][m] for j in seg), .1)
                                    for m in others)
            spells.append({"array": k, "name": names[k], "from": usable[span[0]][0].isoformat(),
                           "to": usable[span[-1]][0].isoformat(), "pct": _pct(c, e), "others_pct": round(ref * 100),
                           "short_kwh": round(max(e * min(ref, 1) - c, 0)),
                           "ongoing": run[-1] == len(usable) - 1})
    ratios = sorted(sum(c) / sum(e) for _d, e, c in usable if sum(e) > 20)
    pick = lambda q: round(ratios[int(q * (len(ratios) - 1))] * 100) if ratios else None  # noqa: E731
    return {
        "recent": None if perf_now is None else {
            "from": window_from.isoformat(), "to": usable[-1][0].isoformat(),
            "pct": [round(p * 100) for p in perf_now], "behind": [r < BEHIND for r in rel_now]},
        "spells": sorted(spells, key=lambda s: s["from"]),
        "day_range_pct": [pick(0.1), pick(0.9)],
    }


def rollup(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Month or year totals over the complete days, so both sides cover the same days. Snow days count: losing sun to
    snow is a normal part of the year. `snow_short` is what the snow days fell short by and `clear_pct` leaves them out."""
    rs = [x for r in rows if (x := r.get("expected")) and x["pct"] is not None]
    if not rs:
        return None
    n = len(rs[0]["arrays"])
    e = [sum(x["arrays"][k] for x in rs) for k in range(n)]
    c = [sum(x["could_arrays"][k] for x in rs) for k in range(n)]
    snow, clear = [x for x in rs if x["snow"]], [x for x in rs if not x["snow"]]
    return {"days": len(rs), "snow_days": len(snow), "kwh": round(sum(e)), "could": round(sum(c)), "pct": _pct(sum(c), sum(e)),
            "snow_short": max(0, round(sum(x["kwh"] - x["could"] for x in snow))),
            "clear_pct": _pct(sum(x["could"] for x in clear), sum(x["kwh"] for x in clear)) if len(clear) >= MIN_WINDOW_DAYS else None,
            "arrays": [round(v) for v in e], "arrays_pct": [_pct(c[k], e[k]) for k in range(n)]}
