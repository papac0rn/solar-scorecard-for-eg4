"""The downloader against a pretend EG4 Monitor Center."""
import os
from datetime import date, timedelta
from types import SimpleNamespace as NS

import demo
import pylxpweb
import pytest
from pylxpweb.exceptions import LuxpowerAuthError
from scorecard import archive, common, login, settings


class FakeEG4:
    calls: list = []
    fail_after = None

    def __init__(self, user, password, base_url, session):
        assert base_url == archive.BASE_URL
        self.ok = password == "right"
        self.plants, self.devices, self.export, self.analytics = self, self, self, self

    async def login(self):
        if not self.ok:
            raise LuxpowerAuthError("no")

    async def close(self):
        pass

    async def get_plants(self, rows):
        return NS(rows=[NS(plantId="1", name="Home")])

    async def get_devices(self, plant):
        dev = lambda s, t, m: NS(serialNum=s, deviceType=t, deviceTypeText4APP=m, deviceTypeText=m)  # noqa: E731
        return NS(rows=[dev("GRID", archive.GRIDBOSS, "GridBOSS"), dev("AAA", 6, "FlexBOSS21"), dev("DEMO000000", 6, "18KPV")])

    async def export_data(self, serial, a, b):
        FakeEG4.calls.append((serial, a, b))
        if FakeEG4.fail_after is not None and len(FakeEG4.calls) > FakeEG4.fail_after:
            raise OSError("down")
        return next((v for (first, _last), v in self.files.items() if first == a), b"")

    async def get_month_daily_energy(self, serial, year, month):
        return NS(days=[])


@pytest.fixture
def eg4(monkeypatch):
    demo.make(common.HOME, 25, 2)
    files = {}
    for p in common.HISTORY.glob("*.xls"):
        files[tuple(p.stem[7:].split("_to_"))] = p.read_bytes()
        p.unlink()
    for f in (common.INDEX, common.SUMMARIES, common.DAILY_CSV):
        f.unlink(missing_ok=True)
    FakeEG4.files, FakeEG4.calls, FakeEG4.fail_after = files, [], None
    monkeypatch.setattr(pylxpweb, "LuxpowerClient", FakeEG4)
    monkeypatch.setattr(login, "get", lambda: ("me", "right"))

    async def quick(_s):
        pass
    monkeypatch.setattr(archive.asyncio, "sleep", quick)
    return files


def test_setup_lists_inverters_but_not_the_gridboss(eg4):
    r = archive.list_inverters(("me", "right"))
    assert r["status"] == "ok" and [i["model"] for i in r["inverters"]] == ["FlexBOSS21", "18KPV"]
    assert archive.list_inverters(("me", "wrong"))["status"] == "login-failed"


def test_downloads_the_chosen_inverter_then_only_today(eg4):
    r = archive.update()
    assert r["status"] == "ok" and r["saved"] == len(eg4)
    assert {c[0] for c in FakeEG4.calls} == {"DEMO000000"}
    FakeEG4.calls.clear()
    archive.update()
    assert all(a == date.today().isoformat() for _s, a, _b in FakeEG4.calls)


def test_an_interrupted_download_picks_up_where_it_stopped(eg4):
    FakeEG4.fail_after = 1
    assert archive.update()["saved"] == 1
    FakeEG4.fail_after = None
    first_day = (date.today() - timedelta(days=25)).isoformat()
    FakeEG4.calls.clear()
    archive.update()
    assert FakeEG4.calls and all(a != first_day for _s, a, _b in FakeEG4.calls)


def test_wrong_password(eg4, monkeypatch):
    monkeypatch.setattr(login, "get", lambda: ("me", "wrong"))
    assert archive.update()["status"] == "login-failed"


def test_lock_left_by_a_closed_window_is_ignored_but_a_live_one_is_not(eg4):
    archive._Lock.path.write_text("999999999")
    with archive._Lock():
        assert archive.update()["status"] == "busy"        # held by this very process
    archive._Lock.path.write_text(str(os.getpid()))
    assert archive.update()["status"] == "busy"
    archive._Lock.path.unlink()


def test_changing_the_inverter_sets_the_old_archive_aside(eg4):
    s, r = settings.load()
    settings.save({**s, "inverter": {"serial": "AAA", "model": "FlexBOSS21"}}, r)
    assert not common.INDEX.exists() and list(common.HOME.glob("data-previous-*"))
