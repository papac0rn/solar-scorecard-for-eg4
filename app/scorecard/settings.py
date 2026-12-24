"""The settings form ↔ config\\system.json and config\\rates.json. No window code here, so it can be tested.

A form is a flat dict of what the settings window shows (numbers may be text). Hand-made additions to the files, such
as extra investments or older rate rows, survive a save as long as the matching form fields weren't changed.
"""
from __future__ import annotations

import json
import re
import ssl
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from typing import Any

from . import expected
from .common import CONFIG, DATA, load_pure, read_json, write_json

GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
DETAIL_DAYS = 730          # how far back to try for 5-minute data
DAILY_YEARS = 10           # ... and for daily totals
DIRECTIONS = {"South": 180, "Southeast": 135, "Southwest": 225, "East": 90, "West": 270, "Northeast": 45,
              "Northwest": 315, "North": 0}
# AC output limit from EG4's spec sheets; other models are left for the owner to fill in from the label
OUTPUT_KW = {"FLEXBOSS21": 16.0, "FLEXBOSS18": 13.0, "18KPV": 12.0}
PROJECTION = {"rate_escalation_pct": 2.0, "fixed_premium_escalation_pct": 3.0, "pv_degradation_pct": 0.5,
              "battery_degradation_pct": 2.0, "battery_life_years": 15, "discount_rate_pct": 5.0, "horizon_years": 25,
              "inverter_replacement": {"year": 12, "cost": None}, "property_tax_per_year": None}


class FormError(ValueError):
    """`problems` is a list of (page, message)."""

    def __init__(self, problems: list[tuple[str, str]]):
        super().__init__("; ".join(m for _p, m in problems))
        self.problems = problems


def model_key(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def output_kw(model: str) -> float | None:
    k = model_key(model)
    return next((v for name, v in OUTPUT_KW.items() if name in k), None)


def parse_date(text: Any) -> date | None:
    if isinstance(text, date):
        return text
    t = str(text or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y"):
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    return None


def parse_number(text: Any) -> float | None:
    t = re.sub(r"[$,%¢\s]", "", str(text if text is not None else ""))
    try:
        v = float(t)
    except ValueError:
        return None
    return v if abs(v) < 1e9 else None        # also drops nan and inf


def parse_direction(text: Any) -> float | None:
    t = str(text or "").strip()
    word = re.sub(r"[^a-z]", "", t.split("(")[0].lower())
    for name, deg in DIRECTIONS.items():
        if word == name.lower():
            return float(deg)
    v = parse_number(re.sub(r"(°|deg(rees)?)", "", t))
    return v if v is not None and 0 <= v <= 360 else None


def direction_text(deg: float | None) -> str:
    if deg is None:
        return ""
    return next((n for n, d in DIRECTIONS.items() if d == deg % 360), f"{deg:g}")


def find_place(query: str) -> list[dict[str, Any]]:
    """Towns matching a name or ZIP code, from Open-Meteo. Coordinates are rounded to about 5 miles right here."""
    q = urllib.parse.urlencode({"name": query.strip(), "count": 8, "language": "en", "format": "json"})
    req = urllib.request.Request(f"{GEOCODE}?{q}", headers={"User-Agent": "solar-scorecard-for-eg4"})
    with urllib.request.urlopen(req, timeout=20, context=expected._tls()) as r:
        found = json.loads(r.read().decode("utf-8")).get("results") or []
    return [{"label": ", ".join(x for x in (f.get("name"), f.get("admin1"), f.get("country_code")) if x),
             "lat": round(f["latitude"], 1), "lon": round(f["longitude"], 1), "tz": f.get("timezone") or "America/New_York"}
            for f in found]


# Files → form


def _show(v: Any, digits: int = 4) -> str:
    return "" if v in (None, "") else f"{round(float(v), digits):.{digits}f}".rstrip("0").rstrip(".")


def _net(system: dict[str, Any], category: str) -> float:
    from .build import _net as net
    return sum(net(i, category) for i in system.get("investments", []))


def to_form(system: dict[str, Any], rates: dict[str, Any]) -> dict[str, Any]:
    r = (sorted(rates.get("rates", []), key=lambda x: x["from"]) or [{}])[-1]
    exp = system.get("expected") or {}
    names = (system.get("report_settings") or {}).get("array_names") or []
    arrays = exp.get("arrays") or [{"name": n} for n in names]
    batt = [i["date"] for i in system.get("investments", [])
            if i.get("category") == "battery" or (i.get("allocation") or {}).get("battery")]
    est = system.get("estimated_savings") or []
    return {
        "inverter": system.get("inverter") or {},
        "start": (system.get("install") or {}).get("upgrade") or system.get("archive_start") or "",
        "battery_kwh": _show(system.get("battery_kwh")),
        "ceiling_kw": _show((system.get("clipping") or {}).get("ceiling_kw")),
        "arrays": [{"name": a.get("name", ""), "direction": direction_text(a.get("azimuth")), "tilt": _show(a.get("tilt")),
                    "panel_kw": _show(a.get("panel_kw"))} for a in arrays],
        "place": system.get("place"),
        "import_c": _show(r["import"] * 100) if r else "", "export_c": _show(r["export"] * 100) if r else "",
        "fixed_solar": _show(r.get("fixed_dg")), "fixed_plain": _show(r.get("fixed_gs")),
        "tax_pct": _show(rates.get("sales_tax_pct")), "rates_from": r.get("from", ""),
        "solar_cost": _show(_net(system, "solar") or None, 2), "battery_cost": _show(_net(system, "battery") or None, 2),
        "battery_date": min(batt) if batt else "",
        "est_per_year": _show(est[0].get("per_year"), 2) if est else "",
        "cd_pct": _show((system.get("cd_rate") or {}).get("apy", 0) * 100 or None),
    }


# Form → files


def from_form(form: dict[str, Any], system: dict[str, Any], rates: dict[str, Any],
              today: date | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """The new (system, rates). Raises FormError naming everything that needs fixing."""
    today = today or date.today()
    bad: list[tuple[str, str]] = []
    was = to_form(system, rates)
    changed = lambda *keys: any(str(form.get(k) or "") != str(was.get(k) or "") for k in keys)  # noqa: E731

    def number(key: str, page: str, label: str, need: bool = False, lo: float = 0, hi: float = 1e9) -> float | None:
        raw = str(form.get(key) or "").strip()
        if not raw:
            if need:
                bad.append((page, f"{label}: please fill this in (0 is fine)."))
            return None
        v = parse_number(raw)
        if v is None or not lo <= v <= hi:
            bad.append((page, f"{label}: “{raw}” doesn't look right."))
            return None
        return v

    def day(key: str, page: str, label: str) -> date | None:
        raw = str(form.get(key) or "").strip()
        v = parse_date(raw)
        if v is None or v > today or v.year < 2000:
            bad.append((page, f"{label}: enter a date like 6/15/2024, not in the future."))
            return None
        return v

    inv = form.get("inverter") or {}
    if not inv.get("serial"):
        bad.append(("login", "Sign in to EG4 and pick your inverter."))
    start = day("start", "system", "Solar running since")
    battery = number("battery_kwh", "system", "Battery size")
    ceiling = number("ceiling_kw", "system", "Inverter output limit", hi=1000)

    arrays = []
    for i, a in enumerate(form.get("arrays") or [], 1):
        name = str(a.get("name") or "").strip() or f"Array {i}"
        rec: dict[str, Any] = {"name": name, "azimuth": None, "tilt": None}
        if str(a.get("direction") or "").strip():
            rec["azimuth"] = parse_direction(a["direction"])
            if rec["azimuth"] is None:
                bad.append(("system", f"{name}: pick a direction, or type degrees from 0 (north) to 359."))
        for key, label, hi in (("tilt", "tilt", 90), ("panel_kw", "panel size", 1000)):
            if str(a.get(key) or "").strip():
                v = parse_number(a[key])
                if v is None or not 0 <= v <= hi:
                    bad.append(("system", f"{name}: the {label} doesn't look right."))
                elif key == "tilt" or v:
                    rec[key] = v
        arrays.append(rec)
    if not arrays:
        bad.append(("system", "Add at least one array."))
    if len({a["name"] for a in arrays}) < len(arrays):
        bad.append(("system", "Give each array its own name."))

    imp = number("import_c", "rates", "Price you pay per kWh", need=True, hi=500)
    exp = number("export_c", "rates", "Credit per kWh you send back", need=True, hi=500)
    fs = number("fixed_solar", "rates", "Monthly fixed charge", need=True, hi=10000)
    fp = number("fixed_plain", "rates", "Monthly fixed charge without solar", hi=10000)
    tax = number("tax_pct", "rates", "Tax on the bill", hi=50) or 0.0
    rfrom = parse_date(form.get("rates_from")) or start
    if str(form.get("rates_from") or "").strip() and parse_date(form.get("rates_from")) is None:
        bad.append(("rates", "Prices in effect since: enter a date like 6/15/2024."))

    solar_cost = number("solar_cost", "cost", "Solar cost")
    batt_cost = number("battery_cost", "cost", "Battery cost")
    batt_date = start
    if batt_cost and str(form.get("battery_date") or "").strip():
        batt_date = day("battery_date", "cost", "Battery running since")
    if batt_cost and not solar_cost:
        bad.append(("cost", "Enter the solar cost too, or leave both blank."))
    est = number("est_per_year", "cost", "Savings per year before the data starts")
    cd = number("cd_pct", "cost", "CD or savings rate", hi=30)

    rows = sorted((dict(r) for r in rates.get("rates", [])), key=lambda r: r["from"])
    if rows and rfrom and rfrom.isoformat() < rows[-1]["from"] and len(rows) > 1:
        bad.append(("rates", f"Prices in effect since: your latest price started {rows[-1]['from']}. Use that date or a later one."))
    if bad:
        raise FormError(bad)

    s = json.loads(json.dumps(system))
    s["schema"] = 1
    s["inverter"] = {"serial": inv["serial"], "model": inv.get("model", "")}
    s["system_name"] = inv.get("model") or s.get("system_name", "")
    floor = today.replace(year=today.year - DAILY_YEARS, day=1)
    s["archive_start"] = max(start, floor).isoformat()
    if changed("start") or not s.get("detail_start"):
        s["detail_start"] = max(start, today - timedelta(days=DETAIL_DAYS)).isoformat()
    s["install"] = {**s.get("install", {}), "upgrade": start.isoformat()}
    s["battery_kwh"] = battery or 0
    s["clipping"] = {**(s.get("clipping") or {}), "ceiling_kw": ceiling or None}
    limits = load_pure("const").SYSTEM_PROFILES.get("FlexBOSS21") if "FLEXBOSS21" in model_key(inv.get("model", "")) else None
    s["report_settings"] = {"nominal_voltage": 240, "temp_unit": "f", **(s.get("report_settings") or {}),
                            "array_names": [a["name"] for a in arrays], "output_ceiling_kw": ceiling or 0}
    if limits:
        s["report_settings"].setdefault("mppt_limits_a", [float(x) for x in limits["mppt_limits_a"].split(",")])
        s["report_settings"].setdefault("pv_max_v", limits["pv_max_v"])

    place = form.get("place")
    s["place"] = place
    old = {a.get("name"): a for a in (s.get("expected") or {}).get("arrays", [])}
    for a in arrays:       # a hand-set size only holds for the same tilt and direction
        o = old.get(a["name"], {})
        if o.get("kw_per_kwm2") and (o.get("tilt"), o.get("azimuth")) == (a["tilt"], a["azimuth"]):
            a["kw_per_kwm2"] = o["kw_per_kwm2"]
    keep = {k: v for k, v in (s.get("expected") or {}).items() if k in ("iam", "spell_notes")}
    s["expected"] = {"iam": 0.05, **keep, "arrays": arrays}
    if place:
        s["expected"].update(tz=place["tz"], weather={"lat": round(place["lat"], 1), "lon": round(place["lon"], 1),
                                                      "models": expected.models_for(place["lat"], place["lon"])})

    if changed("solar_cost", "battery_cost", "battery_date", "start") or "investments" not in s:
        s["investments"] = []
        if solar_cost:
            s["investments"].append({"date": start.isoformat(), "label": "Solar", "category": "solar", "net_cost": solar_cost})
        if batt_cost:
            s["investments"].append({"date": batt_date.isoformat(), "label": "Battery", "category": "battery", "net_cost": batt_cost})
    if changed("est_per_year", "start") or "estimated_savings" not in s:
        s["estimated_savings"] = [{"start": start.isoformat(), "end": None, "per_year": est}] if est else []
    s["projection"] = {**PROJECTION, **(s.get("projection") or {})}
    s.setdefault("tax_equiv_rate", 0.25)
    if changed("cd_pct"):
        s["cd_rate"] = {"apy": round(cd / 100, 5), "as_of": today.isoformat(), "source": "entered in Settings"} if cd else None

    r = json.loads(json.dumps({k: v for k, v in rates.items() if k != "rates"}))
    r["sales_tax_pct"] = tax
    r.setdefault("tax_on_credit", False)
    row = {"from": rfrom.isoformat(), "import": round(imp / 100, 6), "export": round(exp / 100, 6), "fixed_dg": fs,
           "fixed_gs": fs if fp is None else fp, "capacity": rows[-1].get("capacity", 0.0) if rows else 0.0}
    if not rows:
        rows = [row]
    elif changed("import_c", "export_c", "fixed_solar", "fixed_plain", "rates_from"):
        if len(rows) == 1 and row["from"] < rows[0]["from"] or row["from"] == rows[-1]["from"]:
            rows[-1] = row                    # a correction
        else:
            rows.append(row)                  # a new price; older days keep the old one
    r["rates"] = rows
    return s, r


class Busy(Exception):
    pass


def load() -> tuple[dict[str, Any], dict[str, Any]]:
    return read_json(CONFIG / "system.json", {}), read_json(CONFIG / "rates.json", {})


def save(system: dict[str, Any], rates: dict[str, Any]) -> None:
    """Write both files. Another inverter's data can't be mixed with this one's, so that archive is set aside."""
    old = (load()[0].get("inverter") or {}).get("serial")
    if old and old != system["inverter"]["serial"] and DATA.exists():
        from . import archive
        try:
            with archive._Lock():
                pass
            DATA.rename(DATA.with_name(f"data-previous-{datetime.now():%Y%m%d-%H%M%S}"))
        except (archive.Busy, OSError) as err:
            raise Busy from err
    write_json(CONFIG / "rates.json", rates, indent=2)
    write_json(CONFIG / "system.json", system, indent=2)
