"""Solar Scorecard for EG4.

    main.py launch        the desktop icon: first-time setup, then update, build and open the report
    main.py settings      open the settings window
    main.py task          the daily background update
    main.py update [--retry-empty]
    main.py build
    main.py serve [port]
    main.py status
    main.py clear-login   remove the saved EG4 login
"""
from __future__ import annotations

import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "launch"
    if cmd == "launch":
        from scorecard import launcher
        return launcher.run()
    if cmd == "settings":
        from scorecard import launcher
        return launcher.run(settings=True)
    if cmd == "task":
        from scorecard import pipeline
        return pipeline.task()
    if cmd == "clear-login":
        from scorecard import login
        print("Login removed." if login.clear() else "No login was stored.")
        return 0
    if cmd == "update":
        from scorecard import archive
        r = archive.update(print, retry_empty="--retry-empty" in argv)
        print(r)
        return 0 if r["status"] in ("ok", "current") else 1
    if cmd == "build":
        from scorecard import pipeline
        pipeline.rebuild(print)
        return 0
    if cmd == "serve":
        from scorecard import server
        return server.serve(int(argv[1]) if len(argv) > 1 else None)
    if cmd == "status":
        from scorecard import archive, common, login
        print({"configured": common.configured(), "login_stored": login.get() is not None, **archive.data_through()})
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    # -I (isolated mode) leaves the script folder off the path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(main(sys.argv[1:]))
