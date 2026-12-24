"""Paths, settings files and the loader for the checks engine (a copy of EG4 Solar Report's checks)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import types
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent          # the app folder
# Everything personal lives outside the app folder, so an update can replace the app and never touch it
HOME = Path(os.environ.get("SOLAR_SCORECARD_HOME") or ROOT.parent)
if not os.environ.get("SOLAR_SCORECARD_HOME") and not (HOME / "installed.json").exists():
    HOME = ROOT.parent / "local"                       # running straight from a source checkout
CONFIG = HOME / "config"
DATA = HOME / "data"
HISTORY = DATA / "exports"                             # .xls exports, kept forever
INDEX = DATA / "index.json"
SUMMARIES = DATA / "summaries.json"                    # cache
DAILY_CSV = DATA / "daily-energy.csv"
LOG = DATA / "update.log"
DASH = HOME / "dashboard"
ENGINE = ROOT / "engine"
PYTHONW = Path(sys.executable).with_name("pythonw.exe")
PORTS = range(8766, 8776)

_PKG = "eg4sr_pure"


def load_pure(name: str):
    """Load one of the engine modules (analyzer, clipping, charts ...)."""
    full = f"{_PKG}.{name}"
    if full in sys.modules:
        return sys.modules[full]
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(ENGINE)]
        sys.modules[_PKG] = pkg
    spec = importlib.util.spec_from_file_location(full, ENGINE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data: Any, indent: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=indent, separators=None if indent else (",", ":")), encoding="utf-8")
    tmp.replace(path)


def system() -> dict[str, Any]:
    return read_json(CONFIG / "system.json", {})


def configured() -> bool:
    return (CONFIG / "system.json").exists() and (CONFIG / "rates.json").exists()


def engine() -> dict[str, Any]:
    return read_json(ENGINE / "ENGINE.json", {})


def fingerprint(*parts: Any) -> str:
    """Short hash of whatever a cached result depends on, so a change recalculates it."""
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:12]


def log_line(text: str) -> None:
    """One line per run in data\\update.log. Never pass a login, serial number or address here."""
    DATA.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now().isoformat(timespec='seconds')} {text}\n")
