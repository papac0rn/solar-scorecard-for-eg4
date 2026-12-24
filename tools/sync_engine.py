"""Copy the report engine (the checks, charts and code tables) from the EG4 Solar Report repo into app/engine/.

    python -I tools/sync_engine.py [git-ref]        default ref: origin/main

Expects ha-eg4-solar-report checked out beside this repo. The program runs on this fixed copy. Run this
to take a newer version, then `app/main.py build`: the cached days are recalculated when the engine changes.
clipping.py is maintained here (it was never part of the published integration).
"""
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT.parent / "ha-eg4-solar-report"
PKG = "custom_components/eg4_solar_report"
FILES = ("analyzer.py", "charts.py", "codes.py", "const.py", "gridprot.py")

# Fixes not yet in the integration: (file, text it has, text it should have). Skipped once the source has changed.
PATCHES: tuple[tuple[str, str, str], ...] = ()


def git(*args: str) -> bytes:
    return subprocess.run(["git", "-C", str(SOURCE), *args], check=True, capture_output=True).stdout


def main() -> None:
    ref = sys.argv[1] if len(sys.argv) > 1 else "origin/main"
    commit = git("rev-parse", "--short", f"{ref}^{{commit}}").decode().strip()
    contents = {name: git("show", f"{commit}:{PKG}/{name}") for name in FILES}   # read all before writing any
    version = json.loads(git("show", f"{commit}:{PKG}/manifest.json"))["version"]
    for name, old, new in PATCHES:
        old, new = old.encode(), new.encode()
        applied = contents[name].count(old) == 1
        contents[name] = contents[name].replace(old, new) if applied else contents[name]
        print(f"Fix for {name}: " + ("applied." if applied else "not applied, check whether the source has it now."))
    engine = ROOT / "app" / "engine"
    engine.mkdir(exist_ok=True)
    for name, data in contents.items():
        (engine / name).write_bytes(data)
    (engine / "ENGINE.json").write_text(json.dumps(
        {"version": version, "commit": commit, "synced": date.today().isoformat()}, indent=2) + "\n", encoding="utf-8")
    print(f"Engine is now {version} ({commit}).")


if __name__ == "__main__":
    main()
