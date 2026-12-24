import json
import threading
import urllib.error
import urllib.request

import demo
import pytest
from scorecard import common, pipeline, server


def get(url, host=None):
    req = urllib.request.Request(url, headers={"Host": host} if host else {})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status, r.read()


def test_pages_and_day_report():
    demo.make(common.HOME, 5, 2)
    pipeline.rebuild(lambda _m: None)
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    try:
        assert b"Solar Scorecard" in get(base + "/")[1]
        assert server._probe(port) == "mine"
        day = max(json.loads((common.DASH / "data.json").read_text(encoding="utf-8"))["days"], key=lambda r: r["date"])["date"]
        rep = json.loads(get(f"{base}/api/day/{day}")[1])
        assert rep["ok"] and rep["charts"] and len(rep["report"]["checks"]) > 15 and rep["savings"]["total"]
        with pytest.raises(urllib.error.HTTPError) as e:       # a web page can't reach it under another name
            get(base + "/data.json", host="evil.example")
        assert e.value.code == 403
        with pytest.raises(urllib.error.HTTPError):
            get(base + "/../config/system.json")
    finally:
        httpd.shutdown()
