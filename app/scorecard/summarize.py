"""Per-day physical summaries from the archive, cached in summaries.json (savings are applied at build time).

Day totals come from the engine's analyzer (PV = ΣePv*, import = eToUser, export = eToGrid, load = eInv + eToUser −
eToGrid − eRec, the grid power that charged the battery). Clipped samples come from clipping.py at the inverter's output limit in system.json; the lost energy comes
from sunmodel.py once the arrays are known, else from clipping.py's shoulder fit. Flow attribution (PV→load,
PV→battery, battery→load) is computed per sample and only used to split the measured totals.
"""
from __future__ import annotations

import csv
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Callable

from . import expected, sunmodel
from .archive import load_index, refresh_index
from .common import DAILY_CSV, HISTORY, INDEX, SUMMARIES, engine, fingerprint, load_pure, read_json, system, write_json

VERSION = 2
PROFILE_BINS = 96            # 15-minute bins for the time-of-day heatmap
MIN_SAMPLES_FOR_CLIP = 200   # partial days are not fitted

Progress = Callable[[str], None]


def report_settings() -> dict[str, Any]:
    s = dict(system().get("report_settings", {}))
    s.setdefault("battery_kwh", system().get("battery_kwh"))
    return s


def cache_version() -> str:
    """Changes when this module, the engine, or a setting the summaries depend on changes."""
    cfg = system()
    return f"{VERSION}-" + fingerprint(engine().get("commit"), report_settings(), cfg.get("clipping"), expected.clip_model())


def code_history(before: date | None = None) -> dict[str, list[str]]:
    """The days each fault or warning came up on, across the archive (days the grid explains are left out).
    With `before`, only the 30 days up to it, which is all a report on that day looks at."""
    out: dict[str, list[str]] = defaultdict(list)
    for d, s in sorted(read_json(SUMMARIES, {}).get("days", {}).items()):
        if before and not before - timedelta(days=30) < date.fromisoformat(d) <= before:
            continue
        for c in s.get("codes") or []:
            if c["own"]:
                out[c["code"]].append(d)
    return dict(out)


def _r(v: float | None, n: int = 2) -> float | None:
    return None if v is None else round(v, n)


def summarize_day(d: date, rows: list[dict[str, Any]]) -> dict[str, Any]:
    analyzer, clipping = load_pure("analyzer"), load_pure("clipping")
    cfg = system()
    log = analyzer.Log(rows)
    ctx = analyzer._build_ctx(log, report_settings(), d, d)
    row = ctx.daily[0]
    n, dt = len(log), log.interval / 60
    pv = ctx.pv_kw
    load_kw, ch, dis = log.kw("pLoad"), log.kw("pCharge"), log.kw("pDisCharge")
    soc = log.f("SOC(%)")

    # Flow attribution per sample (research §2), as energy
    pv_load = pv_bat = bat_load = grid_bat = 0.0
    for i in range(n):
        e_pv, e_ld = (pv[i] or 0) * dt, (load_kw[i] or 0) * dt
        e_ch, e_dis = (ch[i] or 0) * dt, (dis[i] or 0) * dt
        a = min(e_pv, e_ld)
        b = min(e_ch, max(e_pv - a, 0))
        pv_load += a
        pv_bat += b
        grid_bat += max(e_ch - b, 0)
        bat_load += min(e_dis, max(e_ld - a, 0))

    p, ld, imp, exp = row["pv"], row["load"], row["import"], row["export"]
    grid_chg = min(analyzer._day_total(log.f("eRecDay"), log.t), imp)   # bought to charge the battery, not house load
    to_batt = min(pv_bat, max(p - exp, 0))
    from_grid = min(imp - grid_chg, ld)
    from_batt = min(bat_load, max(ld - from_grid, 0))
    balance = {
        "pv_self": _r(max(p - exp - to_batt, 0)), "pv_batt": _r(to_batt), "pv_export": _r(exp),
        "load_solar": _r(max(ld - from_grid - from_batt, 0)), "load_batt": _r(from_batt), "load_grid": _r(from_grid),
        "residual": _r(p + imp + row["discharge"] - ld - exp - row["charge"]),
    }

    # SOC low point and nights held at the reserve (flat at the minimum, not discharging, in the dark ≥ 30 min)
    socs = [(v, log.t[i]) for i, v in enumerate(soc) if v is not None]
    soc_min, soc_min_t = (min(socs, key=lambda x: x[0]) if socs else (None, None))
    flat = sum(1 for i in range(n) if soc[i] is not None and soc_min is not None and soc[i] <= soc_min + 0.5
               and (pv[i] or 0) < 0.05 and (dis[i] or 0) < 0.2) * log.interval
    at_reserve = soc_min is not None and soc_min <= 60 and flat >= 30

    # 15-minute PV profile (kW), None where there were no samples
    sums, counts = [0.0] * PROFILE_BINS, [0] * PROFILE_BINS
    for i, t in enumerate(log.t):
        if pv[i] is None:
            continue
        k = (t.hour * 60 + t.minute) * PROFILE_BINS // 1440
        sums[k] += pv[i]
        counts[k] += 1
    profile = [round(s / c, 2) if c else None for s, c in zip(sums, counts)]

    # Clipping
    clip = None
    cc = cfg.get("clipping", {})
    ceiling = float(cc.get("ceiling_kw") or 0)
    if ceiling and n >= MIN_SAMPLES_FOR_CLIP:
        mppt = [[None if v is None else v / 1000 for v in log.f(f"ppv{k}")] for k in (1, 2, 3)
                if any((v or 0) > 0 for v in log.f(f"ppv{k}"))]
        day = clipping.Day(t=log.t, pv=pv, pinv=log.kw("pinv"), charge=ch, discharge=dis, load=load_kw, soc=soc,
                           interval_min=log.interval, pv_mppt=mppt)
        c = clipping.clipping(day, ceiling)
        lost, uncertain, model = c.lost_kwh, c.uncertain, expected.clip_model()
        if model:
            _pot, lost, factor = sunmodel.estimate(day, ceiling, model, c.clipped, float(cc.get("charge_max_kw", 12)))
            uncertain = factor is None
        clip = {"minutes": round(c.clip_minutes, 1), "lost_kwh": _r(lost), "uncertain": uncertain,
                "method": "sun-model" if model else "shoulder-fit"}

    codes = [{"code": o["code"], "name": o["name"], "kind": o["kind"], "count": o["count"], "minutes": o["minutes"],
              "first": o["first"][11:16], "own": bool(o["days"]), "meaning": o["meaning"], "action": o["action"],
              "severity": o["verdict"]}
             for kind in ("fault", "warning") for o in analyzer.code_occurrences(ctx, kind)]

    full = 1440 / log.interval if log.interval else 360
    return {
        "date": d.isoformat(), "source": "5min",
        "samples": n, "interval_min": round(log.interval, 1),
        "completeness_pct": round(min(n / full, 1) * 100), "partial": row["partial"], "through": row["through"],
        "pv": p, "arrays": row["arrays"], "peak_kw": row["peak_kw"],
        "load": ld, "grid_charge": _r(grid_chg, 1), "import": imp, "export": exp, "charge": row["charge"], "discharge": row["discharge"],
        "self_suff_pct": row["self_pct"],
        "self_cons_pct": round((p - exp) / p * 100, 1) if p > 0 else None,
        "soc_min": soc_min, "soc_min_t": soc_min_t.strftime("%H:%M") if soc_min_t else None,
        "soc_max": row["soc_max"], "at_reserve": at_reserve,
        "flows": {"pv_load": _r(pv_load), "pv_bat": _r(pv_bat), "grid_bat": _r(grid_bat), "bat_load": _r(bat_load)},
        "balance": balance, "clip": clip, "profile": profile,
        "v_max": row["v_max"], "h_over": row["h_over"], "codes": codes,
        "lifetime": {k: _r(max((v for v in log.f(col) if v is not None), default=None), 1)
                     for k, col in (("pv1", "ePv1All"), ("pv2", "ePv2All"), ("pv3", "ePv3All"), ("inv", "eInvAll"),
                                    ("import", "eToUserAll"), ("export", "eToGridAll"), ("charge", "eChgAll"),
                                    ("discharge", "eDisChgAll"))},
    }


def _daily_tier() -> dict[str, dict[str, Any]]:
    """Days from daily-energy.csv (raw 0.1 kWh), for days with no 5-minute data."""
    out: dict[str, dict[str, Any]] = {}
    if not DAILY_CSV.exists():
        return out
    named = len(report_settings().get("array_names") or [])
    with open(DAILY_CSV, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            def g(k: str) -> float:
                try:
                    return float(r.get(k) or 0) / 10
                except ValueError:
                    return 0.0
            arrays = [g("ePv1Day"), g("ePv2Day"), g("ePv3Day")]
            while len(arrays) > max(named, 1) and not arrays[-1]:
                arrays.pop()
            pv = round(sum(arrays), 1) or g("ePvDay")
            if not any((pv, g("eInvDay"), g("eToUserDay"))):
                continue
            imp, exp = g("eToUserDay"), g("eToGridDay")
            grid_chg = min(g("eRecDay"), imp)   # bought to charge the battery, not house load
            load = round(max(g("eInvDay") + imp - exp - grid_chg, 0), 1)
            out[r["date"]] = {
                "date": r["date"], "source": "daily", "partial": False,
                "pv": round(pv, 1), "arrays": [round(a, 1) for a in arrays], "load": load, "grid_charge": round(grid_chg, 1),
                "import": round(imp, 1), "export": round(exp, 1),
                "charge": round(g("eChgDay"), 1), "discharge": round(g("eDisChgDay"), 1),
                "self_suff_pct": round(max(1 - imp / load, 0) * 100, 1) if load > 0 else None,
                "self_cons_pct": round((pv - exp) / pv * 100, 1) if pv > 0 else None,
                "balance": {"pv_export": round(exp, 1), "load_grid": round(min(imp - grid_chg, load), 1),
                            "residual": round(pv + imp + g("eDisChgDay") - load - exp - g("eChgDay"), 2)},
            }
    return out


def refresh(progress: Progress | None = None) -> dict[str, Any]:
    """Bring summaries.json up to date with the index; returns {'version', 'days'} for every archived day."""
    progress = progress or (lambda _m: None)
    idx = refresh_index(load_index(), progress)
    write_json(INDEX, idx)
    cache = read_json(SUMMARIES, {})
    version = cache_version()
    if cache.get("version") != version:
        cache = {"version": version, "days": {}}
    days: dict[str, Any] = cache["days"]
    todo: dict[str, list[str]] = defaultdict(list)
    for d, rec in idx.get("days", {}).items():
        key = f"{rec['file']}|{rec['fetched']}"
        if days.get(d, {}).get("_key") != key:
            todo[rec["file"]].append(d)
    if todo:
        analyzer = load_pure("analyzer")
        total = sum(len(v) for v in todo.values())
        done = 0
        for name, ds in sorted(todo.items()):
            _h, rows = analyzer.parse_export((HISTORY / name).read_bytes())
            by_day: dict[str, list] = defaultdict(list)
            for r in rows:
                by_day[r["_t"].date().isoformat()].append(r)
            for d in sorted(ds):
                done += 1
                progress(f"Summarizing {d}  ({done}/{total})")
                if len(by_day.get(d, [])) < 2:
                    continue
                s = summarize_day(date.fromisoformat(d), by_day[d])
                s["_key"] = f"{name}|{idx['days'][d]['fetched']}"
                days[d] = s
        write_json(SUMMARIES, cache)
    out = {d: v for d, v in days.items() if d in idx.get("days", {})}
    for d, v in _daily_tier().items():
        if d not in out:
            out[d] = v
    return {"version": version, "days": dict(sorted(out.items())), "index": idx,
            "generated": datetime.now().isoformat(timespec="seconds")}
