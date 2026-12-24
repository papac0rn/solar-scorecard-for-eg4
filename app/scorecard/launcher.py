"""The desktop icon: first-time setup, then a small progress window that updates, rebuilds and opens the report."""
from __future__ import annotations

import queue
import subprocess
import threading
import tkinter as tk
import webbrowser
from tkinter import ttk

from . import archive, login, pipeline, server, setup_window
from .common import PYTHONW, ROOT, configured

MESSAGES = {
    "login-failed": "EG4 didn't accept the saved login. Enter it again.",
    "no-login": "",
}


def run(settings: bool = False) -> int:
    root = tk.Tk()
    if settings or not configured():
        root.withdraw()
        if not setup_window.show(root, first_time=not configured()):
            root.destroy()
            return 0
        root.deiconify()
    root.title("Solar Scorecard for EG4")
    root.resizable(False, False)
    frm = ttk.Frame(root, padding=18)
    frm.grid()
    ttk.Label(frm, text="Solar Scorecard for EG4", font=("Segoe UI", 12, "bold")).grid(column=0, row=0, sticky="w")
    status = tk.StringVar(value="Checking for new data…")
    ttk.Label(frm, textvariable=status, width=52).grid(column=0, row=1, sticky="w", pady=(6, 8))
    bar = ttk.Progressbar(frm, mode="indeterminate", length=380)
    bar.grid(column=0, row=2)
    bar.start(12)
    first_run = archive.data_through()["last_day"] is None
    if first_run:
        ttk.Label(frm, text="The first download can take 10 minutes or more. You can close this window and start again "
                            "later; it picks up where it stopped.", wraplength=380, justify="left").grid(column=0, row=3, pady=(8, 0), sticky="w")
    change = ttk.Button(frm, text="Settings…")
    change.grid(column=0, row=4, sticky="e", pady=(10, 0))
    q: queue.Queue = queue.Queue()
    state = {"tries": 0, "note": ""}

    def ask_login(message: str = "") -> bool:
        return login.prompt_gui(root, message)

    def open_settings() -> None:
        subprocess.Popen([str(PYTHONW), "-I", str(ROOT / "main.py"), "settings"], cwd=str(ROOT), close_fds=True)
        root.destroy()

    change.configure(command=open_settings)

    def worker() -> None:
        try:
            r = archive.update(lambda m: q.put(("msg", m)))
            q.put(("updated", r))
        except Exception as err:  # noqa: BLE001
            q.put(("updated", {"status": f"error ({type(err).__name__})"}))

    def builder(note: str) -> None:
        try:
            pipeline.rebuild(lambda m: q.put(("msg", m)))
            q.put(("msg", "Opening the report"))
            url = server.ensure_running()
            q.put(("open", (url, note)))
        except Exception as err:  # noqa: BLE001
            q.put(("fail", f"Something went wrong: {type(err).__name__}: {err}"))

    def start_update() -> None:
        state["tries"] += 1
        threading.Thread(target=worker, daemon=True).start()

    def poll() -> None:
        try:
            while True:
                kind, val = q.get_nowait()
                if kind == "msg":
                    status.set(val)
                elif kind == "updated":
                    st = val["status"]
                    if st in ("no-login", "login-failed") and state["tries"] < 3:
                        if ask_login(MESSAGES.get(st, "")):
                            start_update()
                            continue
                        state["note"] = "No EG4 login saved: showing the data already downloaded."
                    elif st == "busy":
                        state["note"] = "A background update is running; showing the data downloaded so far."
                    elif st == "no-inverter":
                        state["note"] = "This EG4 account has no inverter. Check the login in Settings."
                    elif st not in ("ok", "current"):
                        state["note"] = f"Couldn't reach EG4 ({st}); showing the data already downloaded."
                    status.set("Building…")
                    threading.Thread(target=builder, args=(state["note"],), daemon=True).start()
                elif kind == "open":
                    url, note = val
                    webbrowser.open(url)
                    status.set(note or "Opened in your browser.")
                    bar.stop()
                    root.after(4000 if note else 1200, root.destroy)
                elif kind == "fail":
                    bar.stop()
                    status.set(val)
        except queue.Empty:
            pass
        root.after(150, poll)

    def first() -> None:
        start_update()

    root.after(100, first)
    root.after(150, poll)
    root.mainloop()
    return 0
