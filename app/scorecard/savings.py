"""Savings maths: the bill you'd have had without solar, less the bill you have with it.

    bill with solar    = (1+t)·[fixed_solar + import·E_import] − export·E_export·(1+t if tax_on_credit)
    bill without solar = (1+t)·[fixed_plain + (extra_plain + import)·E_load]
    savings            = the difference = rate effect + self-use + export credit

`extra_plain` ("capacity" in rates.json) is any extra price per kWh on the plan without solar, usually 0. Rates are
effective-dated. Fixed charges are prorated per day. Import = eToUser, export = eToGrid.
"""
from __future__ import annotations

import calendar
from datetime import date
from typing import Any

from .common import CONFIG, read_json

_RATES: dict[str, Any] | None = None


def rates() -> dict[str, Any]:
    global _RATES
    if _RATES is None:
        _RATES = read_json(CONFIG / "rates.json", {})
        _RATES["rates"] = sorted(_RATES.get("rates", []), key=lambda r: r["from"])
    return _RATES


def reload() -> None:
    global _RATES
    _RATES = None


def rate_for(d: date) -> tuple[dict[str, Any], bool]:
    """The rate row in effect on `d`, and whether it is assumed (before the first known row)."""
    rows = rates()["rates"]
    s = d.isoformat()
    cur = None
    for r in rows:
        if r["from"] <= s:
            cur = r
    if cur is None:
        return rows[0], True
    return cur, False


def day_savings(d: date, load: float, imp: float, exp: float, fraction_of_day: float = 1.0) -> dict[str, Any]:
    r, before_first = rate_for(d)
    cfg = rates()
    t = cfg.get("sales_tax_pct", 0) / 100
    credit_tax = (1 + t) if cfg.get("tax_on_credit") else 1.0
    frac = fraction_of_day / calendar.monthrange(d.year, d.month)[1]
    f_dg, f_gs = r["fixed_dg"] * frac, r["fixed_gs"] * frac
    base = (1 + t) * (f_gs + (r["capacity"] + r["import"]) * load)
    actual = (1 + t) * (f_dg + r["import"] * imp) - r["export"] * exp * credit_tax
    s_tariff = (1 + t) * ((f_gs - f_dg) + r["capacity"] * load)
    s_self = (1 + t) * r["import"] * (load - imp)
    s_export = r["export"] * exp * credit_tax
    return {
        "total": round(base - actual, 4),
        "tariff": round(s_tariff, 4),
        "self": round(s_self, 4),
        "export": round(s_export, 4),
        "bill_base": round(base, 4),
        "bill_actual": round(actual, 4),
        "energy_cost": round((1 + t) * r["import"] * imp - r["export"] * exp * credit_tax, 4),
        "assumed": before_first or bool(r.get("assumed")),
        "rate_from": r["from"],
    }


def footer() -> str:
    r, cfg = rates()["rates"][-1], rates()
    tax = cfg.get("sales_tax_pct", 0)
    return (f"Rates: you pay ${r['import']:.4f}/kWh and are credited ${r['export']:.4f}/kWh; fixed charge "
            f"${r['fixed_dg']:.2f}/mo with solar vs ${r['fixed_gs']:.2f}/mo without"
            + (f" (+ ${r['capacity']:.4f}/kWh)" if r.get("capacity") else "")
            + (f"; {tax:g}% tax" + ("" if cfg.get("tax_on_credit") else ", not applied to the credit") if tax else "") + ".")
