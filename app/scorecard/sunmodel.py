"""Sun position, clear-sky light, and the energy lost to clipping from a clear-sky model of each array.

On a clipped sample the potential is the model scaled by the day's clear-moment level: on broken-cloud days the clipped
samples are the sunny moments. On one FlexBOSS21 system a blind test recovered 61 % of the hidden excess, so treat the
result as a floor.

Pure Python. Power is kW; times are naive local datetimes.
"""
from __future__ import annotations

import math
import statistics
from datetime import datetime
from typing import Any, Sequence
from zoneinfo import ZoneInfo

ALBEDO = 0.2
CLEAR_MIN = 0.85     # a sample is a clear moment when actual ≥ this × model
MIN_CLEAR = 5        # fewer clear moments than this → factor 1.0 and the day is flagged uncertain


def sun(t: datetime, lat: float, lon: float, tz: ZoneInfo) -> tuple[float, float]:
    """(zenith°, azimuth° clockwise from north). NOAA general solar position."""
    u = t.replace(tzinfo=tz).astimezone(ZoneInfo("UTC"))
    hr = u.hour + u.minute / 60 + u.second / 3600
    g = 2 * math.pi / 365 * (u.timetuple().tm_yday - 1 + (hr - 12) / 24)
    eqt = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g) - 0.014615 * math.cos(2 * g)
                    - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    ha = math.radians((hr * 60 + eqt + 4 * lon) / 4 - 180)
    la = math.radians(lat)
    cz = max(min(math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha), 1), -1)
    z = math.acos(cz)
    ca = (math.sin(la) * cz - math.sin(decl)) / (math.cos(la) * (math.sin(z) or 1e-9))
    az = math.degrees(math.acos(max(min(ca, 1), -1)))
    return math.degrees(z), ((az + 180) % 360 if ha > 0 else (540 - az) % 360)


def irradiance(z: float) -> tuple[float, float, float]:
    """Clear-sky (GHI, DNI, DHI) W/m²: Haurwitz GHI, Meinel DNI."""
    if z >= 89.5:
        return 0.0, 0.0, 0.0
    cz = math.cos(math.radians(z))
    ghi = 1098 * cz * math.exp(-0.057 / cz)
    am = 1 / (cz + 0.50572 * (96.07995 - z) ** -1.6364)
    dni = 1361 * 0.7 ** (am ** 0.678)
    return ghi, dni, max(ghi - dni * cz, 0.1 * ghi)


def potential(times: Sequence[datetime], cfg: dict[str, Any]) -> list[float]:
    """Clear-sky DC kW per sample, summed over the arrays in cfg (clipping.model)."""
    tz = ZoneInfo(cfg.get("tz", "America/New_York"))
    out = []
    for t in times:
        z, saz = sun(t, cfg["lat"], cfg["lon"], tz)
        ghi, dni, dhi = irradiance(z)
        total = 0.0
        if ghi > 0:
            zr = math.radians(z)
            for a in cfg["arrays"]:
                tr = math.radians(a["tilt"])
                ca = math.cos(zr) * math.cos(tr) + math.sin(zr) * math.sin(tr) * math.cos(math.radians(saz - a["azimuth"]))
                total += a["kw_per_kwm2"] * (dni * max(ca, 0) + dhi * (1 + math.cos(tr)) / 2
                                             + ghi * ALBEDO * (1 - math.cos(tr)) / 2) / 1000
        out.append(total)
    return out


def estimate(day, ceiling: float, cfg: dict[str, Any], clipped: Sequence[bool], charge_max_kw: float = 12.0):
    """(potential per sample, lost AC kWh, day factor or None). `day` is a clipping.Day."""
    n = len(day.t)
    mod = potential(day.t, cfg)

    def constrained(i: int) -> bool:
        at = (day.pinv[i] or 0) >= ceiling - 0.5
        ch = day.charge[i] or 0
        return at and not (ch >= 0.5 and (day.soc[i] or 0) < 95 and ch < charge_max_kw - 0.5)

    ratios = [(day.pv[i] or 0) / mod[i] for i in range(n) if mod[i] > 3 and not constrained(i)]
    clear = [r for r in ratios if r >= CLEAR_MIN]
    factor = statistics.median(clear) if len(clear) >= MIN_CLEAR else None
    f = factor or 1.0
    pot = [max(f * mod[i], day.pv[i] or 0) for i in range(n)]
    eff = float(cfg.get("inverter_eff", 0.958))
    lost = sum(pot[i] - (day.pv[i] or 0) for i in range(n) if clipped[i]) * day.interval_min / 60 * eff
    return pot, lost, factor
