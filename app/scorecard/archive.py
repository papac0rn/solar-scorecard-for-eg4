"""The archive of EG4 exports and the catch-up updater.

- `data\\exports\\export-<start>_to_<end>.xls`: 5-minute exports, one sheet per day, kept forever, so a day EG4
  later purges is still here.
- `index.json`: which file holds each day, how complete it is, and days EG4 returned nothing for.
- `daily-energy.csv`: daily totals (EG4 keeps these longer than the 5-minute data); raw 0.1 kWh units.

A day is final once it has 20 h of samples or was fetched at least 2 h after it ended (an outage day stays short).
Final days are never fetched again; today's partial day is re-fetched when the copy is over 30 minutes old.
"""
from __future__ import annotations

import asyncio
import csv
import os
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Callable

from . import login
from .common import DAILY_CSV, DATA, HISTORY, INDEX, load_pure, log_line, read_json, system, write_json

BASE_URL = "https://monitor.eg4electronics.com"
XLS_SIGNATURE = b"\xd0\xcf\x11\xe0"
CHUNK_DAYS = 10            # the Monitor Center returns at most 10 day-sheets per export
GRIDBOSS = 9
TODAY_REFRESH_MIN = 30
FULL_SPAN_H = 20
INDEX_VERSION = 1

Progress = Callable[[str], None]


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _span_name(a: date, b: date) -> str:
    return f"export-{a.isoformat()}_to_{b.isoformat()}.xls"


# Index


def load_index() -> dict[str, Any]:
    idx = read_json(INDEX, {})
    if idx.get("version") != INDEX_VERSION:
        idx = {"version": INDEX_VERSION, "files": {}, "nodata": {}, "daily_months": {}}
    return idx


def _scan_file(path) -> dict[str, Any]:
    analyzer = load_pure("analyzer")
    _h, rows = analyzer.parse_export(path.read_bytes())
    by_day: dict[str, list[datetime]] = defaultdict(list)
    for r in rows:
        by_day[r["_t"].date().isoformat()].append(r["_t"])
    days = {}
    for d, ts in by_day.items():
        ts = sorted(set(ts))
        days[d] = {"samples": len(ts), "span_h": round((ts[-1] - ts[0]).total_seconds() / 3600, 2),
                   "last": ts[-1].isoformat(timespec="minutes")}
    return days


def refresh_index(idx: dict[str, Any], progress: Progress | None = None) -> dict[str, Any]:
    """Index new or changed export files and pick the best file for each day."""
    files = idx.setdefault("files", {})
    present = {p.name: p for p in HISTORY.glob("export-*.xls")}
    for name in list(files):
        if name not in present:
            del files[name]
    for name, p in sorted(present.items()):
        st = p.stat()
        rec = files.get(name)
        if rec and rec["mtime"] == int(st.st_mtime) and rec["size"] == st.st_size:
            continue
        if progress:
            progress(f"Reading {name}")
        try:
            days = _scan_file(p)
        except Exception:  # noqa: BLE001 - a damaged file is skipped, not fatal
            days = {}
        files[name] = {"mtime": int(st.st_mtime), "size": st.st_size,
                       "fetched": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"), "days": days}
    best: dict[str, dict[str, Any]] = {}
    for name, rec in files.items():
        for d, info in rec["days"].items():
            cur = best.get(d)
            key = (info["samples"], rec["fetched"])
            if cur is None or key > (cur["samples"], cur["fetched"]):
                best[d] = {**info, "file": name, "fetched": rec["fetched"]}
    for d, info in best.items():
        ended = datetime.combine(_d(d) + timedelta(days=1), datetime.min.time())
        info["final"] = info["span_h"] >= FULL_SPAN_H or datetime.fromisoformat(info["fetched"]) >= ended + timedelta(hours=2)
    idx["days"] = dict(sorted(best.items()))
    return idx


def prune_superseded(idx: dict[str, Any]) -> list[str]:
    """Delete export files whose every day is held, at least as completely, by another file."""
    removed = []
    for name, rec in list(idx["files"].items()):
        days = rec["days"]
        if days and all(idx["days"].get(d, {}).get("file") not in (None, name)
                        and idx["days"][d]["samples"] >= info["samples"] for d, info in days.items()):
            try:
                (HISTORY / name).unlink()
                removed.append(name)
                del idx["files"][name]
            except OSError:
                pass
    return removed


def archive_start() -> date:
    """First day of daily totals."""
    return _d(system().get("archive_start") or date.today().replace(day=1).isoformat())


def detail_start() -> date:
    """First day to ask for at 5-minute detail (EG4 doesn't keep it forever, so setup limits how far back to try)."""
    return max(archive_start(), _d(system().get("detail_start") or archive_start().isoformat()))


def missing_days(idx: dict[str, Any], today: date | None = None) -> list[date]:
    """Days to fetch: not final and not known-empty, through yesterday; plus today when its copy is stale."""
    today = today or date.today()
    out = []
    d = detail_start()
    while d < today:
        s = d.isoformat()
        if not idx["days"].get(s, {}).get("final") and s not in idx.get("nodata", {}):
            out.append(d)
        d += timedelta(days=1)
    rec = idx["days"].get(today.isoformat())
    if rec is None or datetime.now() - datetime.fromisoformat(rec["fetched"]) > timedelta(minutes=TODAY_REFRESH_MIN):
        out.append(today)
    return out


def chunks(days: list[date]) -> list[tuple[date, date]]:
    """Consecutive runs of days, cut into pieces of at most CHUNK_DAYS."""
    out: list[tuple[date, date]] = []
    for d in days:
        if out and d == out[-1][1] + timedelta(days=1) and (d - out[-1][0]).days < CHUNK_DAYS:
            out[-1] = (out[-1][0], d)
        else:
            out.append((d, d))
    return out


def months_to_fetch(idx: dict[str, Any], downloaded: bool) -> list[tuple[int, int]]:
    today = date.today()
    m = archive_start().replace(day=1)
    out = []
    while m <= today:
        key = f"{m.year}-{m.month:02d}"
        rec = idx.get("daily_months", {}).get(key)
        month_end = (m + timedelta(days=32)).replace(day=1)
        final = rec and datetime.fromisoformat(rec) >= datetime.combine(month_end, datetime.min.time()) + timedelta(hours=2)
        current = m.year == today.year and m.month == today.month
        if rec is None or (not final and (downloaded or not current)):
            out.append((m.year, m.month))
        m = month_end
    return out


def _merge_daily(rows: list[dict[str, Any]]) -> None:
    existing: dict[str, dict[str, Any]] = {}
    if DAILY_CSV.exists():
        with open(DAILY_CSV, newline="", encoding="utf-8") as f:
            existing = {r["date"]: r for r in csv.DictReader(f)}
    for r in rows:
        existing[r["date"]] = r
    fields = list(dict.fromkeys(k for r in existing.values() for k in r))
    tmp = DAILY_CSV.with_suffix(".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(existing[k] for k in sorted(existing))
    tmp.replace(DAILY_CSV)


# Lock: the scheduled task and the desktop icon may start together


class Busy(Exception):
    pass


def _alive(pid: int) -> bool:
    """Is that process still running? (Closing the window during a download leaves the lock file behind.)"""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return True
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    h = k32.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() == 5            # access denied: it exists
    code = ctypes.c_ulong()
    k32.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
    k32.CloseHandle(ctypes.c_void_p(h))
    return code.value == 259                           # STILL_ACTIVE


class _Lock:
    path = DATA / ".update.lock"

    def _stale(self) -> bool:
        try:
            pid = int(self.path.read_text(encoding="ascii") or 0)
            return pid > 0 and not _alive(pid) or time.time() - self.path.stat().st_mtime > 6 * 3600
        except (OSError, ValueError):
            return False

    def __enter__(self):
        HISTORY.mkdir(parents=True, exist_ok=True)
        try:
            if self.path.exists() and self._stale():
                self.path.unlink()
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except (FileExistsError, PermissionError) as err:
            raise Busy from err
        os.write(fd, str(os.getpid()).encode("ascii"))
        os.close(fd)
        return self

    def __exit__(self, *exc):
        try:
            self.path.unlink()
        except OSError:
            pass


# Update


async def _inverters(client) -> list[dict[str, Any]]:
    out = []
    plants = await client.plants.get_plants(rows=50)
    for p in plants.rows:
        devs = await client.devices.get_devices(int(p.plantId))
        for d in devs.rows:
            if d.serialNum and d.deviceType != GRIDBOSS:
                out.append({"serial": d.serialNum, "model": d.deviceTypeText4APP or d.deviceTypeText or "Inverter",
                            "station": p.name})
    return out


def list_inverters(creds: tuple[str, str]) -> dict[str, Any]:
    """Sign in once and list the account's inverters, for setup. {'status': 'ok'|'login-failed'|..., 'inverters': [...]}"""
    async def go() -> dict[str, Any]:
        import aiohttp
        from pylxpweb import LuxpowerClient
        from pylxpweb.exceptions import LuxpowerAuthError
        async with aiohttp.ClientSession() as session:
            client = LuxpowerClient(creds[0], creds[1], base_url=BASE_URL, session=session)
            try:
                await client.login()
                found = await _inverters(client)
                await client.close()
            except LuxpowerAuthError:
                return {"status": "login-failed", "inverters": []}
            except Exception as err:  # noqa: BLE001
                return {"status": f"connect-failed ({type(err).__name__})", "inverters": []}
        return {"status": "ok" if found else "no-inverter", "inverters": found}
    return asyncio.run(go())


async def _download(plan: list[tuple[date, date]], months: list[tuple[int, int]], creds: tuple[str, str],
                    progress: Progress, idx: dict[str, Any]) -> dict[str, Any]:
    import aiohttp
    from pylxpweb import LuxpowerClient
    from pylxpweb.exceptions import LuxpowerAuthError

    stats = {"calls": 0, "saved": 0, "empty_days": 0, "failed": 0, "months": 0}
    async with aiohttp.ClientSession() as session:
        client = LuxpowerClient(creds[0], creds[1], base_url=BASE_URL, session=session)
        try:
            await client.login()
        except LuxpowerAuthError:
            stats["error"] = "login-failed"
            return stats
        except Exception as err:  # noqa: BLE001
            stats["error"] = f"connect-failed ({type(err).__name__})"
            return stats
        serial = (system().get("inverter") or {}).get("serial")
        if not serial:
            found = await _inverters(client)
            if not found:
                stats["error"] = "no-inverter"
                return stats
            serial = found[0]["serial"]
        total = sum((b - a).days + 1 for a, b in plan)
        done = 0
        for a, b in plan:
            progress(f"Downloading {a:%b %d}" + (f" – {b:%b %d}" if b != a else "") + f"  ({done}/{total} days)")
            stats["calls"] += 1
            try:
                content = await client.export.export_data(serial, a.isoformat(), b.isoformat())
            except Exception:  # noqa: BLE001
                stats["failed"] += 1
                content = None
            if content and content.startswith(XLS_SIGNATURE):
                target = HISTORY / _span_name(a, b)
                target.write_bytes(content)
                stats["saved"] += 1
                got = set(_scan_file(target))
            elif content is not None:
                got = set()
            else:
                got = None  # failed: retry next run
            if got is not None:
                d = a
                while d <= b:
                    if d.isoformat() not in got and d < date.today():
                        idx.setdefault("nodata", {})[d.isoformat()] = datetime.now().isoformat(timespec="seconds")
                        stats["empty_days"] += 1
                    d += timedelta(days=1)
            write_json(INDEX, idx)
            done += (b - a).days + 1
            await asyncio.sleep(2)  # be gentle with the Monitor Center
        rows = []
        for year, month in months:
            progress(f"Daily totals {year}-{month:02d}")
            stats["calls"] += 1
            try:
                hist = await client.analytics.get_month_daily_energy(serial, year, month)
            except Exception:  # noqa: BLE001
                stats["failed"] += 1
                continue
            for e in hist.days:
                try:
                    day = date(year, month, e.day)
                except ValueError:
                    continue
                if day <= date.today():
                    rows.append({"date": day.isoformat(), **e.model_dump(exclude={"day"})})
            idx.setdefault("daily_months", {})[f"{year}-{month:02d}"] = datetime.now().isoformat(timespec="seconds")
            stats["months"] += 1
            await asyncio.sleep(1)
        if rows:
            _merge_daily(rows)
        await client.close()
    return stats


def update(progress: Progress | None = None, retry_empty: bool = False) -> dict[str, Any]:
    """Fetch whatever is missing. Returns a status dict; `status` is ok / current / no-login / login-failed / busy /
    connect-failed / no-inverter."""
    progress = progress or (lambda _m: None)
    try:
        with _Lock():
            idx = refresh_index(load_index(), progress)
            if retry_empty:
                idx["nodata"] = {}
            plan = chunks(missing_days(idx))
            months = months_to_fetch(idx, downloaded=bool(plan))
            if not plan and not months:
                write_json(INDEX, idx)
                log_line("current: no download calls")
                return {"status": "current", "calls": 0}
            creds = login.get()
            if not creds:
                log_line("no login stored")
                return {"status": "no-login"}
            progress("Signing in to EG4")
            stats = asyncio.run(_download(plan, months, creds, progress, idx))
            del creds
            progress("Indexing")
            refresh_index(idx, progress)
            removed = prune_superseded(idx)
            write_json(INDEX, idx)
            status = stats.pop("error", "ok")
            log_line(f"{status}: calls={stats['calls']} files_saved={stats['saved']} empty_days={stats['empty_days']} "
                     f"failed={stats['failed']} months={stats['months']} pruned={len(removed)}")
            return {"status": status, **stats}
    except Busy:
        return {"status": "busy"}


def data_through(idx: dict[str, Any] | None = None) -> dict[str, Any]:
    idx = idx or load_index()
    days = idx.get("days", {})
    finals = [d for d, r in days.items() if r.get("final")]
    last = max(days) if days else None
    return {"complete_through": max(finals) if finals else None, "last_day": last,
            "last_sample": days[last]["last"] if last else None,
            "earliest": min(days) if days else None, "nodata_days": len(idx.get("nodata", {}))}
