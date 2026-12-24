"""Day view: the HA report for one day (same analyzer and SVG charts as the integration) plus that day's savings.
Final days are cached in dashboard\\days\\."""
from __future__ import annotations

import json
from datetime import date
from typing import Any

from . import savings
from .archive import load_index
from .common import DASH, HISTORY, engine, fingerprint, load_pure
from .summarize import code_history, report_settings

KEEP = ("verdict", "summary", "detail", "chips", "stats", "daily", "totals", "findings", "actions", "array_labels",
        "thresholds", "through", "samples", "interval_min", "temp_unit", "alarms", "temperatures", "checks")


def day_report(d: date) -> dict[str, Any]:
    cache = DASH / "days" / f"{d.isoformat()}.json"
    idx = load_index()
    rec = idx.get("days", {}).get(d.isoformat())
    if rec is None:
        return {"ok": False, "error": "No 5-minute data for this day (daily totals only)."}
    rate, _assumed = savings.rate_for(d)
    tax = 1 + savings.rates().get("sales_tax_pct", 0) / 100
    settings = {**report_settings(), "import_rate": round(rate["import"] * tax, 6), "export_credit": rate["export"],
                "code_history": code_history(d)}
    key = f"{rec['file']}|{rec['fetched']}|" + fingerprint(engine().get("commit"), KEEP, settings, savings.rates())
    if cache.exists():
        cached = json.loads(cache.read_text(encoding="utf-8"))
        if cached.get("_key") == key:
            return cached
    analyzer, charts = load_pure("analyzer"), load_pure("charts")
    report = analyzer.build_report({"inverter": [(HISTORY / rec["file"]).read_bytes()]}, settings, d, d)
    svgs = charts.render_all(report.pop("_chart_series"), {**settings, **report["thresholds"]})
    day = report["daily"][0]
    out = {
        "ok": True,
        "date": d.isoformat(),
        "report": {k: report.get(k) for k in KEEP},
        "charts": {k: v.decode("utf-8") for k, v in svgs.items()},
        "savings": savings.day_savings(d, day["load"], day["import"], day["export"]),
        "_key": key,
    }
    if rec.get("final"):
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(out), encoding="utf-8")
    return out
