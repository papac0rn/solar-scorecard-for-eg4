"""Update + rebuild, for the icon and the scheduled task."""
from __future__ import annotations

from typing import Callable

from . import archive
from .common import configured, log_line

Progress = Callable[[str], None]


def rebuild(progress: Progress) -> None:
    from . import build, expected, summarize
    progress("Building summaries")
    summaries = summarize.refresh(progress)
    if expected.update_fit(summaries["days"], progress):
        progress("Learned your panel sizes, going over the days once more")
        summaries = summarize.refresh(progress)
    progress("Building the report")
    build.build(summaries, progress)


def task() -> int:
    """The daily background update: quiet, low priority, does nothing when current or not set up yet."""
    if not configured():
        return 0
    r = archive.update()
    if r["status"] in ("ok", "current"):
        try:
            rebuild(lambda _m: None)
        except Exception as err:  # noqa: BLE001
            log_line(f"build failed: {type(err).__name__}: {err}")
            return 1
    return 0 if r["status"] in ("ok", "current", "busy") else 1
