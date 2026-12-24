"""Rollups, savings and payback → dashboard\\data.json and the self-contained dashboard\\index.html.

The page template (template.html) gets the data inlined at the `__DATA__` marker, so it opens even without the local
server; the server adds the day reports.
"""
from __future__ import annotations

import calendar
import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from . import archive, expected, savings
from . import VERSION
from .common import DASH, engine, load_pure, system, write_json

TEMPLATE = Path(__file__).with_name("template.html")
SUM_KEYS = ("pv", "load", "import", "export", "charge", "discharge")
BAL_KEYS = ("pv_self", "pv_batt", "pv_export", "load_solar", "load_batt", "load_grid", "residual")
SAV_KEYS = ("total", "tariff", "self", "export", "bill_base", "bill_actual", "energy_cost", "solar", "battery")


def _r(v: float | None, n: int = 1) -> float | None:
    return None if v is None else round(v, n)


def _battery_investments(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    return [i for i in cfg.get("investments", [])
            if i.get("category") == "battery" or (i.get("allocation") or {}).get("battery")]


def battery_value(dd: date, s: dict[str, Any], in_service: date | None) -> float:
    """What the battery added to the bill that day: load it served at retail incl. tax, less the export credit its
    solar charge would have earned, less grid charging at retail. Round-trip losses fall out (charge > discharge)."""
    if in_service is None or dd < in_service:
        return 0.0
    r, _ = savings.rate_for(dd)
    retail = (1 + savings.rates().get("sales_tax_pct", 0) / 100) * r["import"]
    f = s.get("flows")
    if f:
        return retail * f["bat_load"] - r["export"] * f["pv_bat"] - retail * f["grid_bat"]
    # Daily-totals tier: no flows, so all discharge counts as load served and all charge as solar
    return retail * (s.get("discharge") or 0) - r["export"] * (s.get("charge") or 0)


def _day_rows(summ: dict[str, Any]) -> list[dict[str, Any]]:
    batt = _battery_investments(system())
    batt_start = date.fromisoformat(min(i["date"] for i in batt)) if batt else None
    out = []
    for d, s in summ["days"].items():
        dd = date.fromisoformat(d)
        r, _assumed = savings.rate_for(dd)
        row = {k: v for k, v in s.items() if not k.startswith("_") and k not in ("flows", "lifetime")}
        row["codes"] = [c["code"] for c in s.get("codes") or []]
        row["savings"] = savings.day_savings(dd, s["load"], s["import"], s["export"])
        clip = s.get("clip")
        row["clip_usd"] = round(clip["lost_kwh"] * r["export"], 3) if clip else None
        row["bat_load"] = (s.get("flows") or {}).get("bat_load")
        bv = battery_value(dd, s, batt_start)
        row["savings"]["battery"] = round(bv, 4)
        row["savings"]["solar"] = round(row["savings"]["total"] - bv, 4)
        out.append(row)
    return out


def _rollup(rows: list[dict[str, Any]], battery_kwh: float) -> dict[str, Any]:
    t: dict[str, Any] = {k: round(sum(r.get(k) or 0 for r in rows), 1) for k in SUM_KEYS}
    n = max(len(r.get("arrays") or []) for r in rows)
    t["arrays"] = [round(sum(((r.get("arrays") or []) + [0] * n)[k] for r in rows), 1) for k in range(n)]
    t["days"] = len(rows)
    t["days_5min"] = sum(1 for r in rows if r["source"] == "5min")
    t["days_daily"] = sum(1 for r in rows if r["source"] == "daily")
    t["partial_days"] = [r["date"] for r in rows if r.get("partial")]
    t["self_suff_pct"] = _r(max(1 - t["import"] / t["load"], 0) * 100) if t["load"] > 0 else None
    t["self_cons_pct"] = _r((t["pv"] - t["export"]) / t["pv"] * 100) if t["pv"] > 0 else None
    t["cycles"] = _r(t["discharge"] / battery_kwh) if battery_kwh else None
    t["rte_pct"] = _r(t["discharge"] / t["charge"] * 100) if t["charge"] > 0 else None
    bal = defaultdict(float)
    for r in rows:
        for k, v in (r.get("balance") or {}).items():
            bal[k] += v or 0
    t["balance"] = {k: round(bal[k], 1) for k in BAL_KEYS if k in bal}
    t["savings"] = {k: round(sum(r["savings"][k] for r in rows), 2) for k in SAV_KEYS}
    t["savings"]["assumed_days"] = sum(1 for r in rows if r["savings"]["assumed"])
    lows = [r for r in rows if r.get("soc_min") is not None]
    if lows:
        lo = min(lows, key=lambda r: r["soc_min"])
        t["soc_min"] = {"soc": lo["soc_min"], "date": lo["date"], "time": lo.get("soc_min_t")}
    t["nights_at_reserve"] = sum(1 for r in rows if r.get("at_reserve"))
    clips = [r for r in rows if r.get("clip")]
    if clips:
        worst = max(clips, key=lambda r: r["clip"]["lost_kwh"])
        t["clip"] = {"minutes": round(sum(r["clip"]["minutes"] for r in clips)),
                     "lost_kwh": round(sum(r["clip"]["lost_kwh"] for r in clips), 1),
                     "usd": round(sum(r["clip_usd"] or 0 for r in clips), 2),
                     "days_at_ceiling": sum(1 for r in clips if r["clip"]["minutes"] > 0),
                     "uncertain_days": sum(1 for r in clips if r["clip"]["minutes"] > 0 and r["clip"]["uncertain"]),
                     "worst_day": {"date": worst["date"], "lost_kwh": worst["clip"]["lost_kwh"],
                                   "minutes": worst["clip"]["minutes"]}}
    ex = expected.rollup(rows)
    if ex:
        t["expected"] = ex
    full = [r for r in rows if not r.get("partial")]
    if full:
        b, w = max(full, key=lambda r: r["pv"]), min(full, key=lambda r: r["pv"])
        t["best_day"] = {"date": b["date"], "pv": b["pv"]}
        t["worst_day"] = {"date": w["date"], "pv": w["pv"]}
    return t


def _net(inv: dict[str, Any], category: str) -> float:
    """An investment's net cost in one category: `allocation` splits a mixed invoice (gross $ per category)."""
    alloc = inv.get("allocation")
    credit = 1 - (inv.get("federal_credit_pct") or 0) / 100
    if alloc:
        return alloc.get(category, 0) * credit
    return inv["net_cost"] if inv.get("category", "solar") == category else 0.0


def _irr(flows: list[tuple[date, float]]) -> float | None:
    """Annual internal rate of return of dated cash flows, by bisection (no numpy). None if there's no sign change."""
    if not flows:
        return None
    t0 = min(d for d, _v in flows)
    pts = [((d - t0).days / 365.25, v) for d, v in flows]

    def npv(r: float) -> float:
        return sum(v / (1 + r) ** t for t, v in pts)
    lo, hi = -0.95, 1.0
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if f_lo * f_mid <= 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
        if hi - lo < 1e-7:
            break
    return (lo + hi) / 2


def _months(start: date, end: date):
    m = start.replace(day=1)
    while m < end:
        yield m
        m = (m + timedelta(days=32)).replace(day=1)


FULL_YEAR = 330          # measured days needed before a payback date means anything


def _payback(rows: list[dict[str, Any]], cfg: dict[str, Any]) -> dict[str, Any]:
    """Up to three payback lines: solar (headline) and, when a battery cost was entered, battery and whole system. Each
    is a ledger of measured (and, for solar, estimated) savings against its net cost, then a projection from the latest
    365 measured days."""
    invs = cfg.get("investments", [])
    if not invs or any(i.get("net_cost") is None and not i.get("allocation") for i in invs):
        return {"missing": "Add what the system cost in Settings to see payback."}
    proj = cfg.get("projection", {})
    start = date.fromisoformat(min(i["date"] for i in invs))
    upgrade = date.fromisoformat(cfg.get("install", {}).get("upgrade") or start.isoformat())   # measured data counts from here
    batt_inv = _battery_investments(cfg)
    batt_start = date.fromisoformat(min(i["date"] for i in batt_inv)) if batt_inv else upgrade
    today = date.today()
    tax = 1 + savings.rates().get("sales_tax_pct", 0) / 100
    e, ef = proj.get("rate_escalation_pct", 2) / 100, proj.get("fixed_premium_escalation_pct", 3) / 100
    dpv, dbat = proj.get("pv_degradation_pct", 0.5) / 100, proj.get("battery_degradation_pct", 2) / 100
    rdisc = proj.get("discount_rate_pct", 5) / 100
    horizon = int(proj.get("horizon_years", 25))
    batt_life = int(proj.get("battery_life_years", 15))
    inv = proj.get("inverter_replacement") or {}
    inv_date = date(upgrade.year + int(inv.get("year", 12)), upgrade.month, 1) if inv.get("cost") else None
    tax_equiv = float(cfg.get("tax_equiv_rate", 0.25))

    measured = [r for r in rows if date.fromisoformat(r["date"]) >= upgrade]
    before = (date.fromisoformat(measured[0]["date"]) - timedelta(days=1)).isoformat() if measured else today.isoformat()
    est = [{**x, "end": x.get("end") or before} for x in cfg.get("estimated_savings", [])]   # no end = until the data starts
    est = [x for x in est if x["start"] <= x["end"]]
    cutoff = (today - timedelta(days=365)).isoformat()
    recent = [r for r in measured if r["date"] > cutoff]
    n_days = len(recent)
    if not n_days:
        return {"missing": "No measured savings yet"}
    k = 365 / n_days
    run = {key: sum(r["savings"][key] for r in recent) * k for key in ("total", "solar", "battery")}
    fixed = (sum(r["savings"]["tariff"] for r in recent)
             - sum(tax * savings.rate_for(date.fromisoformat(r["date"]))[0]["capacity"] * r["load"] for r in recent)) * k

    def step_solar(m: date) -> float:
        y = (m - today).days / 365.25
        return ((run["solar"] - fixed) * (1 + e) ** y * (1 - dpv) ** y + fixed * (1 + ef) ** y) / 12

    def step_battery(m: date) -> float:
        if m >= date(batt_start.year + batt_life, batt_start.month, 1):
            return 0.0  # past the warranty life: no battery value assumed (research default)
        y = (m - today).days / 365.25
        return run["battery"] * (1 + e) ** y * (1 - dbat) ** y / 12

    def line(name: str, label: str, costs: list[tuple[date, float]], begin: date, key: str, use_est: bool, step,
             years: int, replacement: bool) -> dict[str, Any]:
        cost = sum(c for _d, c in costs)
        flows: list[tuple[date, float]] = [(d, -c) for d, c in costs if c]
        by_day = {r["date"]: r["savings"][key] for r in measured}
        ledger, cum, not_counted = [], 0.0, 0
        for m in _months(begin, today + timedelta(days=1)):
            actual = estimated = 0.0
            for i in range(calendar.monthrange(m.year, m.month)[1]):
                d = m + timedelta(days=i)
                if d < begin or d > today:
                    continue
                s = d.isoformat()
                if s in by_day:
                    actual += by_day[s]
                    continue
                x = next((x for x in est if x["start"] <= s <= x["end"]), None) if use_est else None
                if x:
                    estimated += x["per_year"] / 365.25
                elif upgrade <= d < today:
                    not_counted += 1
            cum += actual + estimated
            flows.append((m, actual + estimated))
            ledger.append({"month": f"{m.year}-{m.month:02d}", "actual": round(actual, 2),
                           "estimated": round(estimated, 2), "cum": round(cum, 2)})
        end = date(begin.year + years, begin.month, 1)
        projection, pc, payback_month = [], cum, None
        npv = cum
        for m in _months((today.replace(day=1) + timedelta(days=32)).replace(day=1), end):
            y = (m - today).days / 365.25
            st = step(m)
            if replacement and inv_date and (m.year, m.month) == (inv_date.year, inv_date.month):
                st -= float(inv["cost"])
            if replacement and proj.get("property_tax_per_year"):
                st -= float(proj["property_tax_per_year"]) / 12
            pc += st
            flows.append((m, st))
            npv += st / (1 + rdisc) ** y
            projection.append({"month": f"{m.year}-{m.month:02d}", "cum": round(pc, 2)})
            if payback_month is None and pc >= cost:
                payback_month = f"{m.year}-{m.month:02d}"
        if payback_month is None and cum >= cost:
            payback_month = next(x["month"] for x in ledger if x["cum"] >= cost)
        annual = run[key]
        rate = _irr(flows)
        return {
            "simple_return_pct": round(annual / cost * 100, 1) if cost else None,
            "irr_pct": None if rate is None else round(rate * 100, 1),
            "tax_equiv_pct": None if rate is None or rate <= 0 else round(rate / (1 - tax_equiv) * 100, 1),
            "name": name, "label": label, "net_cost": round(cost, 2), "in_service": begin.isoformat(),
            "ledger": ledger, "projection": projection,
            "cum_to_date": round(cum, 2), "cum_actual": round(sum(x["actual"] for x in ledger), 2),
            "cum_estimated": round(sum(x["estimated"] for x in ledger), 2),
            "pct_recovered": round(cum / cost * 100, 1) if cost else None,
            "payback_month": payback_month, "annual_savings": round(annual, 2), "annual_basis_days": n_days,
            "simple_payback_years": round(cost / annual, 1) if annual > 0 else None,
            "roi_pct": round((pc - cost) / cost * 100, 1) if cost else None,
            "npv": round(npv - cost, 2), "horizon_end": end.isoformat(), "not_counted_days": not_counted,
        }

    solar_costs = [(date.fromisoformat(i["date"]).replace(day=1), _net(i, "solar")) for i in invs]
    batt_costs = [(date.fromisoformat(i["date"]).replace(day=1), _net(i, "battery")) for i in invs]
    batt_basis = next((i.get("battery_basis") for i in invs if i.get("battery_basis")), None)
    solar = line("solar", "Solar", solar_costs, start, "solar", True, step_solar, horizon, True)
    battery = line("battery", "Battery", batt_costs, batt_start, "battery", False, step_battery, batt_life, False)
    whole = line("whole", "Whole system", solar_costs + batt_costs, start, "total", True,
                 lambda m: step_solar(m) + step_battery(m), horizon, True)
    battery["note"] = ("Backup + small bill savings: each stored kWh is solar that would have earned the export credit, "
                       "used later instead of buying at retail, minus round-trip losses and any grid charging."
                       + (f" Cost {batt_basis}." if batt_basis else ""))
    lines = {"solar": solar, "battery": battery, "whole": whole} if batt_inv else {"solar": solar}
    early = n_days < FULL_YEAR
    if early:            # one season says little about a year, so no return or payback date yet
        for x in (solar, battery, whole):
            x.update(dict.fromkeys(("simple_return_pct", "irr_pct", "tax_equiv_pct", "payback_month", "annual_savings",
                                    "simple_payback_years", "roi_pct", "npv")), projection=[])
    if batt_inv:
        solar["note"] = "Whole-system savings minus the battery's value."
    return {
        **solar,
        "early": {"have": n_days, "need": FULL_YEAR} if early else None,
        "lines": lines,
        "investments": invs,
        "estimated_periods": est,
        "annual_split": {"fixed_premium": round(fixed, 2), "battery": round(run["battery"], 2),
                         "solar": round(run["solar"], 2)},
        "assumptions": {**proj, "battery_life_years": batt_life, "inverter_included": bool(inv_date),
                        "tax_equiv_rate": tax_equiv},
        "cd_rate": cfg.get("cd_rate"),
    }


def _codes(summ: dict[str, Any]) -> list[dict[str, Any]]:
    """Every fault and warning code in the archive with the days it came up on. A code is a pattern when it came up
    on 3 or more days inside 30 (the integration's rule); days the grid explains don't count towards it."""
    analyzer = load_pure("analyzer")
    span, need = timedelta(days=analyzer.HISTORY_DAYS), analyzer.REPEAT_DAYS
    out: dict[str, dict[str, Any]] = {}
    for d, s in summ["days"].items():
        for c in s.get("codes") or []:
            rec = out.setdefault(c["code"], {k: c[k] for k in ("code", "name", "kind", "meaning", "action")} | {"days": []})
            rec["days"].append({"date": d, "count": c["count"], "minutes": c["minutes"], "first": c["first"],
                                "own": c["own"]})
    latest = date.fromisoformat(max(summ["days"])) if summ["days"] else date.today()
    for rec in out.values():
        own = [date.fromisoformat(x["date"]) for x in rec["days"] if x["own"]]
        rec["pattern_days"] = [d.isoformat() for d in own if sum(1 for x in own if d - span < x <= d) >= need]
        rec["recent"] = sum(1 for d in own if d > latest - span)
        rec["pattern_now"] = rec["recent"] >= need
    return sorted(out.values(), key=lambda r: (not r["pattern_now"], r["kind"] != "fault", -len(r["days"])))


def build_data(summ: dict[str, Any], progress: Any = None) -> dict[str, Any]:
    savings.reload()
    cfg = system()
    battery_kwh = float(cfg.get("battery_kwh") or 0)
    rows = _day_rows(summ)
    watch = expected.add(rows, progress)
    by_month, by_year = defaultdict(list), defaultdict(list)
    for r in rows:
        by_month[r["date"][:7]].append(r)
        by_year[r["date"][:4]].append(r)
    months = {m: {"month": m, **_rollup(rs, battery_kwh)} for m, rs in sorted(by_month.items())}
    for m, t in months.items():
        y, mo = int(m[:4]), int(m[5:])
        t["days_in_month"] = calendar.monthrange(y, mo)[1]
        start = date(y, mo, 1)
        have = {r["date"] for r in by_month[m]}
        last = min(date(y, mo, t["days_in_month"]), date.today())
        t["missing_days"] = [(start + timedelta(days=k)).isoformat() for k in range((last - start).days + 1)
                             if (start + timedelta(days=k)).isoformat() not in have
                             and (start + timedelta(days=k)).isoformat() > rows[0]["date"]]
    years = {}
    for y, rs in sorted(by_year.items()):
        t = {"year": int(y), **_rollup(rs, battery_kwh)}
        ms = [months[m] for m in months if m.startswith(y)]
        full = [x for x in ms if not x["missing_days"] and x["days"] >= x["days_in_month"] - 1]
        if full:
            b, w = max(full, key=lambda x: x["savings"]["total"]), min(full, key=lambda x: x["savings"]["total"])
            t["best_month"] = {"month": b["month"], "savings": b["savings"]["total"], "pv": b["pv"]}
            t["worst_month"] = {"month": w["month"], "savings": w["savings"]["total"], "pv": w["pv"]}
        years[y] = t
    through = archive.data_through(summ["index"])
    named = cfg.get("report_settings", {}).get("array_names") or []
    names = [named[k] if k < len(named) else f"Array {k + 1}" for k in range(max((len(r.get("arrays") or []) for r in rows), default=1))]
    rr = savings.rates()
    return {
        "meta": {
            "generated": datetime.now().isoformat(timespec="minutes"),
            **through,
            "arrays": names,
            "system": cfg.get("system_name") or "",
            "version": VERSION,
            "battery_kwh": battery_kwh,
            "ceiling_kw": cfg.get("clipping", {}).get("ceiling_kw"),
            "rates_footer": savings.footer(),
            "rates": rr.get("rates"),
            "sales_tax_pct": rr.get("sales_tax_pct"),
            "tax_on_credit": rr.get("tax_on_credit"),
            "engine": engine().get("version"),
            "notes": [
                "Import = eToUser, export = eToGrid (grid-side meters); load = inverter output + import − export − grid power that charged the battery.",
                "Times are local time, including daylight saving.",
                "Savings = the bill you would have had without solar − the bill you have with it, from the rates in Settings.",
                "Days from the daily-totals tier (EG4 purged their 5-minute data) have no clipping, flows or profile.",
            ],
        },
        "days": rows,
        "months": list(months.values()),
        "years": list(years.values()),
        "payback": _payback(rows, cfg),
        "codes": _codes(summ),
        "expected": watch,
    }


def build(summ: dict[str, Any], progress: Any = None) -> dict[str, Any]:
    data = build_data(summ, progress)
    DASH.mkdir(parents=True, exist_ok=True)
    write_json(DASH / "data.json", data)
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    html = TEMPLATE.read_text(encoding="utf-8").replace("__DATA__", payload, 1)
    tmp = DASH / "index.html.tmp"
    tmp.write_text(html, encoding="utf-8")
    tmp.replace(DASH / "index.html")
    return data
