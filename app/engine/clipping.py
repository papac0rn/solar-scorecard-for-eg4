"""AC-ceiling clipping estimate and the "grid-first mornings" (anti-clip) rule simulation.

Pure Python with no Home Assistant imports and no I/O: every function takes one day's parsed samples. Written for
the one-time April-August 2026 analysis (ANALYSIS-2026-10-24-anticlip) and kept reusable for the monthly report.

Power values are kW, SOC is %, times are datetimes in local time.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime
from typing import Sequence

CLIP_MARGIN_KW = 0.3   # at the ceiling when AC output is within this of it
CHARGE_EFF = 0.95      # battery energy stored per kWh of charge power
DISCHARGE_EFF = 0.95   # load served per kWh drawn from the battery
INV_EFF = 0.955        # AC out per kWh of DC PV: at the 16.0 kW AC ceiling the arrays read about 16.8 kW
TAPER_SOC = 95.0       # above this the BMS tapers charge current
TAPER_KW = 2.0         # charge power allowed in the taper
BATT_IDLE_KW = 0.5     # the battery is not absorbing below this charge power
FULL_SOC = 99.0


@dataclass
class Day:
    t: list[datetime]
    pv: list[float | None]       # total PV (sum of MPPTs)
    pinv: list[float | None]     # inverter AC output
    charge: list[float | None]   # battery charge power
    discharge: list[float | None]
    load: list[float | None]
    soc: list[float | None]
    interval_min: float = 4.0
    pv_mppt: list[list[float | None]] = field(default_factory=list)  # per-MPPT PV, when available


@dataclass
class ClipResult:
    clip_minutes: float = 0.0
    lost_kwh: float = 0.0
    pv_kwh: float = 0.0
    uncertain: bool = False
    fit_r2: float | None = None
    potential: list[float] = field(default_factory=list)  # fitted clear-sky-shaped PV per sample (kW)
    clipped: list[bool] = field(default_factory=list)


def _hours(t: datetime) -> float:
    return t.hour + t.minute / 60 + t.second / 3600


def observed_ceiling(pinv_values: Sequence[float | None], fallback: float = 16.0) -> float:
    """The AC output plateau: the 99.5th percentile of inverter output, if it sits near the expected ceiling."""
    vals = sorted(v for v in pinv_values if v is not None and v > 0)
    if len(vals) < 50:
        return fallback
    p = vals[min(len(vals) - 1, int(len(vals) * 0.995))]
    return round(p, 2) if abs(p - fallback) <= 1.5 else fallback


def _shape(h: float, rise: float, sett: float, k: float) -> float:
    if h <= rise or h >= sett:
        return 0.0
    return math.sin(math.pi * (h - rise) / (sett - rise)) ** k


def _fit_series(hrs: list[float], ys: Sequence[float | None], clipped: Sequence[bool]):
    """Fit y = A·sin(π(t−rise)/(set−rise))^k·(1 + b(t−mid)) to unclipped daylight samples. The (1 + b·…) term skews
    the curve, so an east- or west-facing array fits. Returns (curve, R², peak) or None."""
    lit = [i for i, y in enumerate(ys) if y is not None and y > 0.05]
    if len(lit) < 20:
        return None
    rise, sett = hrs[lit[0]] - 0.15, hrs[lit[-1]] + 0.15
    mid = (rise + sett) / 2
    peak = max(ys[i] for i in lit)
    use = [i for i in lit if not clipped[i] and ys[i] >= 0.15 * peak]
    if len(use) < 10:
        return None
    best = None
    for k10 in range(6, 31, 2):
        k = k10 / 10
        base = [_shape(hrs[i], rise, sett, k) for i in use]
        for b100 in range(-30, 31, 3):
            b = b100 / 100
            sx = [x * max(1 + b * (hrs[i] - mid), 0) for x, i in zip(base, use)]
            den = sum(x * x for x in sx)
            if den <= 0:
                continue
            a = sum(x * ys[i] for x, i in zip(sx, use)) / den
            sse = sum((ys[i] - a * x) ** 2 for x, i in zip(sx, use))
            if best is None or sse < best[0]:
                best = (sse, a, k, b)
    if best is None:
        return None
    sse, a, k, b = best
    vals = [ys[i] for i in use]
    mean = statistics.fmean(vals)
    sst = sum((y - mean) ** 2 for y in vals) or 1e-9
    curve = [a * _shape(h, rise, sett, k) * max(1 + b * (h - mid), 0) for h in hrs]
    return curve, 1 - sse / sst, peak


def fit_potential(day: Day, clipped: Sequence[bool]) -> tuple[list[float], float | None]:
    """The PV the arrays could have made: one fit per MPPT where available, summed; R² is the energy-weighted mean."""
    hrs = [_hours(x) for x in day.t]
    series = day.pv_mppt or [day.pv]
    total = [0.0] * len(day.t)
    r2s = []
    for ys in series:
        fit = _fit_series(hrs, ys, clipped)
        if fit is None:
            # An array too small or cloudy to fit counts as what it actually made
            for i, y in enumerate(ys):
                total[i] += y or 0
            continue
        curve, r2, peak = fit
        r2s.append((r2, peak))
        for i, y in enumerate(curve):
            # Never below what the array actually made
            total[i] += max(y, ys[i] or 0)
    if not r2s:
        return total, None
    weight = sum(pk for _r, pk in r2s) or 1
    return total, sum(r * pk for r, pk in r2s) / weight


def clipping(day: Day, ceiling: float, min_r2: float = 0.75) -> ClipResult:
    """Minutes at the AC ceiling with the battery not absorbing, and the energy lost above it."""
    n = len(day.t)
    clipped = [
        (day.pinv[i] or 0) >= ceiling - CLIP_MARGIN_KW
        and ((day.charge[i] or 0) < BATT_IDLE_KW or (day.soc[i] or 0) >= FULL_SOC)
        for i in range(n)
    ]
    curve, r2 = fit_potential(day, clipped)
    dt = day.interval_min / 60
    res = ClipResult(potential=curve, clipped=clipped, fit_r2=r2)
    res.pv_kwh = sum((p or 0) for p in day.pv) * dt
    res.clip_minutes = sum(clipped) * day.interval_min
    if res.clip_minutes:
        # DC the arrays could have made above what they did, as AC energy
        res.lost_kwh = sum(max(curve[i] - (day.pv[i] or 0), 0) for i in range(n) if clipped[i]) * dt * INV_EFF
    res.uncertain = r2 is None or r2 < min_r2
    return res


@dataclass
class SimResult:
    rule_day: bool = False
    recovered_kwh: float = 0.0
    baseline_lost_kwh: float = 0.0
    sim_lost_kwh: float = 0.0
    shortfall_kwh: float = 0.0       # how much lower the bank ends the day than it really did
    soc_09_actual: float | None = None
    soc_09_sim: float | None = None
    soc_12_actual: float | None = None
    soc_12_sim: float | None = None
    soc_end_actual: float | None = None
    soc_end_sim: float | None = None


def _soc_at(day: Day, series: Sequence[float | None], hour: float) -> float | None:
    best = None
    for t, v in zip(day.t, series):
        if v is None:
            continue
        if _hours(t) <= hour:
            best = v
    return best


def simulate_rule(day: Day, clip: ClipResult, ceiling: float, capacity_kwh: float, gate_kwh: float = 100.0,
                  switch_hour: float = 13.0, charge_max_kw: float = 12.0) -> SimResult:
    """Grid-first (Charge Last) until `switch_hour` on days with PV ≥ `gate_kwh`, battery-first after.

    Before the switch, PV feeds the load and export up to the AC ceiling; only PV above the ceiling charges the
    battery. After it, the battery charges first (up to `charge_max_kw`) and the AC side gets the rest, up to the
    ceiling. Where the real day clipped, the fitted potential is used as the available PV. The bank starts the day at
    its real first SOC and the house load and night use are the real ones.
    """
    out = SimResult()
    potential_kwh = clip.pv_kwh + clip.lost_kwh
    out.rule_day = potential_kwh >= gate_kwh
    out.soc_09_actual = _soc_at(day, day.soc, 9)
    out.soc_12_actual = _soc_at(day, day.soc, 12)
    soc_vals = [v for v in day.soc if v is not None]
    out.soc_end_actual = soc_vals[-1] if soc_vals else None
    if not out.rule_day or not soc_vals:
        out.soc_09_sim, out.soc_12_sim, out.soc_end_sim = out.soc_09_actual, out.soc_12_actual, out.soc_end_actual
        return out
    # The same simple battery model runs twice, battery-first all day (what really happens) and with the rule, so
    # model error cancels in the comparison. The baseline's lost energy is also a check against clip.lost_kwh.
    base_lost, base_soc = _run(day, clip, ceiling, capacity_kwh, 0.0, charge_max_kw, soc_vals[0])
    rule_lost, rule_soc = _run(day, clip, ceiling, capacity_kwh, switch_hour, charge_max_kw, soc_vals[0])
    out.baseline_lost_kwh = base_lost
    out.sim_lost_kwh = rule_lost
    out.recovered_kwh = max(base_lost - rule_lost, 0)
    out.soc_09_sim = _soc_at(day, rule_soc, 9)
    out.soc_12_sim = _soc_at(day, rule_soc, 12)
    out.soc_end_sim = rule_soc[-1]
    out.shortfall_kwh = max((base_soc[-1] - rule_soc[-1]) / 100 * capacity_kwh, 0)
    return out


def _run(day: Day, clip: ClipResult, ceiling: float, capacity_kwh: float, switch_hour: float, charge_max_kw: float,
         start_soc: float) -> tuple[float, list[float]]:
    """Energy lost above the ceiling and the SOC path for one routing policy."""
    dt = day.interval_min / 60
    e = start_soc / 100 * capacity_kwh
    floor = 0.02 * capacity_kwh
    socs: list[float] = []
    lost = 0.0
    for i, t in enumerate(day.t):
        pv = max(day.pv[i] or 0, clip.potential[i] if clip.clipped[i] else 0)
        load = day.load[i] or 0
        room = (capacity_kwh - e) / dt
        soc_now = e / capacity_kwh * 100
        limit = TAPER_KW if soc_now >= TAPER_SOC else charge_max_kw
        room_kw = room / CHARGE_EFF
        if _hours(t) < switch_hour:
            # Grid first (Charge Last): PV serves the AC side up to the ceiling; only the excess charges the battery
            to_batt = min(max(pv - ceiling / INV_EFF, 0), limit, room_kw)
        else:
            # Battery first: PV charges the battery first, the rest goes to the AC side
            to_batt = min(pv, limit, room_kw)
        ac = (pv - to_batt) * INV_EFF
        lost += max(ac - ceiling, 0) * dt
        # The battery covers load the PV doesn't, as it really does (no grid charging)
        from_batt = min(max(load - min(ac, ceiling), 0), max(e - floor, 0) * DISCHARGE_EFF / dt) if ac < load else 0.0
        e += (to_batt * CHARGE_EFF - from_batt / DISCHARGE_EFF) * dt
        socs.append(e / capacity_kwh * 100)
    return lost, socs


def money(recovered_kwh: float, shortfall_kwh: float, export_rate: float, import_rate: float) -> float:
    """Gain: recovered energy at the export credit. Loss: the shortfall later imported instead of exported."""
    return recovered_kwh * export_rate - shortfall_kwh * (import_rate - export_rate)
