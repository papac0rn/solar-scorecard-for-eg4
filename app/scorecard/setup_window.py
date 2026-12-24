"""The settings window: five short pages, used for first-time setup and for changes later."""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable

from . import archive, login, settings

PAGES = (("login", "1. EG4 login"), ("system", "2. Your system"), ("place", "3. Location"),
         ("rates", "4. Electric rates"), ("cost", "5. Cost (optional)"))
LOGIN_TEXT = {"login-failed": "EG4 didn't accept that. Use the same login you use on the EG4 Monitor Center website.",
              "no-inverter": "Signed in, but this account has no inverter."}


class SetupWindow:
    def __init__(self, parent: tk.Tk, first_time: bool):
        self.saved = False
        self.first_time = first_time
        self.system, self.rates = settings.load()
        self.form = settings.to_form(self.system, self.rates)
        self.inverters: list[dict[str, Any]] = [self.form["inverter"]] if self.form["inverter"].get("serial") else []
        self.creds: tuple[str, str] | None = None
        self.places: list[dict[str, Any]] = []
        self.place = self.form["place"]
        self.q: queue.Queue = queue.Queue()
        self.vars: dict[str, tk.StringVar] = {}

        w = self.win = tk.Toplevel(parent)
        w.title("Solar Scorecard for EG4: " + ("setup" if first_time else "settings"))
        w.resizable(False, False)
        outer = ttk.Frame(w, padding=12)
        outer.grid()
        self.book = ttk.Notebook(outer)
        self.book.grid(column=0, row=0)
        self.pages = {}
        for key, title in PAGES:
            f = ttk.Frame(self.book, padding=16)
            f.columnconfigure(1, weight=1)
            self.book.add(f, text=title)
            self.pages[key] = f
        self._login_page()
        self._system_page()
        self._place_page()
        self._rates_page()
        self._cost_page()
        bar = ttk.Frame(outer)
        bar.grid(column=0, row=1, sticky="e", pady=(10, 0))
        ttk.Button(bar, text="Cancel", command=w.destroy).grid(column=0, row=0, padx=4)
        self.back = ttk.Button(bar, text="Back", command=lambda: self._step(-1))
        self.back.grid(column=1, row=0, padx=4)
        self.next = ttk.Button(bar, text="Next", command=lambda: self._step(1))
        self.next.grid(column=2, row=0, padx=4)
        self.done = ttk.Button(bar, text="Save", command=self._save)
        self.done.grid(column=3, row=0, padx=4)
        self.book.bind("<<NotebookTabChanged>>", lambda _e: self._buttons())
        w.protocol("WM_DELETE_WINDOW", w.destroy)
        w.after(150, self._poll)
        self._buttons()
        w.lift()
        w.focus_force()

    # Building blocks

    def _var(self, key: str) -> tk.StringVar:
        return self.vars.setdefault(key, tk.StringVar(value=str(self.form.get(key) or "")))

    def _text(self, page: str, row: int, text: str, small: bool = False) -> None:
        ttk.Label(self.pages[page], text=text, wraplength=560, justify="left", foreground="#666" if small else "").grid(
            column=0, row=row, columnspan=3, sticky="w", pady=(0, 10))

    def _field(self, page: str, row: int, key: str, label: str, unit: str = "", hint: str = "") -> ttk.Entry:
        f = self.pages[page]
        ttk.Label(f, text=label).grid(column=0, row=row, sticky="w", pady=4, padx=(0, 12))
        e = ttk.Entry(f, textvariable=self._var(key), width=14)
        e.grid(column=1, row=row, sticky="w")
        ttk.Label(f, text=f"{unit} ({hint})" if unit and hint else unit or hint, foreground="#666", wraplength=300, justify="left").grid(
            column=2, row=row, sticky="w", padx=(8, 0))
        return e

    def _run(self, kind: str, work: Callable[[], Any]) -> None:
        def go() -> None:
            try:
                self.q.put((kind, work()))
            except Exception as err:  # noqa: BLE001
                self.q.put((kind, err))
        threading.Thread(target=go, daemon=True).start()

    def _poll(self) -> None:
        try:
            while True:
                kind, val = self.q.get_nowait()
                (self._signed_in if kind == "login" else self._found_places)(val)
        except queue.Empty:
            pass
        self.win.after(150, self._poll)

    # Pages

    def _login_page(self) -> None:
        f = self.pages["login"]
        self._text("login", 0, "Sign in with your EG4 Monitor Center account. The password is kept in Windows Credential "
                               "Manager on this computer and is only ever sent to EG4.")
        self.user, self.pw = tk.StringVar(value=(login.get() or ("", ""))[0]), tk.StringVar()
        for row, (label, var, show) in enumerate((("Login name", self.user, ""), ("Password", self.pw, "•")), 1):
            ttk.Label(f, text=label).grid(column=0, row=row, sticky="w", pady=4, padx=(0, 12))
            e = ttk.Entry(f, textvariable=var, show=show, width=32)
            e.grid(column=1, row=row, sticky="w")
            e.bind("<Return>", lambda _e: self._sign_in())
        self.sign = ttk.Button(f, text="Sign in and find my inverter", command=self._sign_in)
        self.sign.grid(column=1, row=3, sticky="w", pady=8)
        self.sign_msg = tk.StringVar(value="" if self.first_time else "Already signed in. Only fill this in to change the login.")
        ttk.Label(f, textvariable=self.sign_msg, wraplength=560).grid(column=0, row=4, columnspan=3, sticky="w", pady=(0, 8))
        ttk.Label(f, text="Inverter").grid(column=0, row=5, sticky="w")
        self.inv_box = ttk.Combobox(f, state="readonly", width=44)
        self.inv_box.grid(column=1, row=5, columnspan=2, sticky="w")
        self.inv_box.bind("<<ComboboxSelected>>", lambda _e: self._picked_inverter())
        self._show_inverters()

    def _show_inverters(self) -> None:
        self.inv_box["values"] = [f"{x.get('model') or 'Inverter'}  (ends in {x['serial'][-4:]})" for x in self.inverters]
        if self.inverters:
            now = (self.form["inverter"] or {}).get("serial")
            self.inv_box.current(next((i for i, x in enumerate(self.inverters) if x["serial"] == now), 0))

    def _sign_in(self) -> None:
        user, pw = self.user.get().strip(), self.pw.get()
        if not user or not pw:
            self.sign_msg.set("Enter both the login name and the password.")
            return
        self.sign.state(["disabled"])
        self.sign_msg.set("Signing in…")

        def work() -> tuple[dict[str, Any], tuple[str, str]]:
            return archive.list_inverters((user, pw)), (user, pw)
        self._run("login", work)

    def _signed_in(self, val: Any) -> None:
        self.sign.state(["!disabled"])
        res = {"status": f"error ({type(val).__name__})", "inverters": []} if isinstance(val, Exception) else val[0]
        if res["status"] != "ok":
            self.sign_msg.set(LOGIN_TEXT.get(res["status"], f"Couldn't reach EG4: {res['status']}. Try again in a minute."))
            return
        self.creds, self.inverters = val[1], res["inverters"]
        self._show_inverters()
        self._picked_inverter()
        self.sign_msg.set("Signed in." + (" This account has more than one inverter. Pick the one to track: the scorecard "
                                          "covers one inverter, not a combined total." if len(self.inverters) > 1 else ""))

    def _picked_inverter(self) -> None:
        i = self.inv_box.current()
        if i < 0:
            return
        same = self.inverters[i]["serial"] == self.form["inverter"].get("serial")
        self.form["inverter"] = {k: self.inverters[i].get(k, "") for k in ("serial", "model")}
        kw = settings.output_kw(self.form["inverter"]["model"])
        if not same or not self._var("ceiling_kw").get():
            self._var("ceiling_kw").set(f"{kw:g}" if kw else "")

    def _system_page(self) -> None:
        f = self.pages["system"]
        self._field("system", 0, "start", "Solar running since", "", "for example 6/15/2024")
        self._field("system", 1, "battery_kwh", "Battery size", "kWh", "all packs together; blank if none")
        self._field("system", 2, "ceiling_kw", "Inverter output limit", "kW AC", "from the label; blank skips the clipping estimate")
        ttk.Label(f, text="Panels: one row for each solar input (MPPT) you use, in the inverter's order.",
                  wraplength=560).grid(column=0, row=3, columnspan=3, sticky="w", pady=(14, 4))
        t = ttk.Frame(f)
        t.grid(column=0, row=4, columnspan=3, sticky="w")
        for c, h in enumerate(("", "Name", "Faces", "Tilt °", "Panels, kW")):
            ttk.Label(t, text=h).grid(column=c, row=0, sticky="w", padx=4)
        self.rows = []
        for i in range(3):
            a = self.form["arrays"][i] if i < len(self.form["arrays"]) else {}
            v = {k: tk.StringVar(value=a.get(k, "")) for k in ("name", "direction", "tilt", "panel_kw")}
            ttk.Label(t, text=f"MPPT {i + 1}").grid(column=0, row=i + 1, padx=4, pady=3)
            ttk.Entry(t, textvariable=v["name"], width=16).grid(column=1, row=i + 1, padx=4)
            ttk.Combobox(t, textvariable=v["direction"], values=list(settings.DIRECTIONS), width=12).grid(column=2, row=i + 1, padx=4)
            ttk.Entry(t, textvariable=v["tilt"], width=8).grid(column=3, row=i + 1, padx=4)
            ttk.Entry(t, textvariable=v["panel_kw"], width=10).grid(column=4, row=i + 1, padx=4)
            self.rows.append(v)
        ttk.Label(f, text="Faces: pick one or type compass degrees (180 is south). Tilt: flat is 0; common roofs are 4/12 = 18, "
                          "6/12 = 27, 8/12 = 34, 12/12 = 45. Panels: watts per panel × number of panels ÷ 1000. "
                          "Blank rows are ignored.", foreground="#666", wraplength=560, justify="left").grid(
            column=0, row=5, columnspan=3, sticky="w", pady=(8, 0))

    def _place_page(self) -> None:
        f = self.pages["place"]
        self._text("place", 0, "Your town tells the scorecard how much sun you really got each day, so it can show what your "
                               "panels should have made. Leave it blank to skip that part.")
        self.town = tk.StringVar()
        ttk.Label(f, text="Town or ZIP code").grid(column=0, row=1, sticky="w", padx=(0, 12))
        e = ttk.Entry(f, textvariable=self.town, width=24)
        e.grid(column=1, row=1, sticky="w")
        e.bind("<Return>", lambda _e: self._look_up())
        ttk.Button(f, text="Find", command=self._look_up).grid(column=2, row=1, sticky="w", padx=8)
        self.place_box = ttk.Combobox(f, state="readonly", width=44)
        self.place_box.grid(column=1, row=2, columnspan=2, sticky="w", pady=8)
        self.place_box.bind("<<ComboboxSelected>>", lambda _e: self._picked_place())
        self.place_msg = tk.StringVar(value=f"Now set to {self.place['label']}." if self.place else "")
        ttk.Label(f, textvariable=self.place_msg, wraplength=560).grid(column=0, row=3, columnspan=3, sticky="w")
        ttk.Button(f, text="Clear the location", command=self._clear_place).grid(column=1, row=4, sticky="w", pady=8)
        self._text("place", 5, "What you type here and then a location rounded to about 5 miles go to Open-Meteo.com, a free "
                               "weather service. Your name, address, serial number and energy data are not sent.", small=True)

    def _look_up(self) -> None:
        if self.town.get().strip():
            self.place_msg.set("Looking…")
            text = self.town.get()
            self._run("place", lambda: settings.find_place(text))

    def _found_places(self, val: Any) -> None:
        if isinstance(val, Exception):
            self.place_msg.set("Couldn't reach Open-Meteo. Check the internet connection and try again.")
            return
        if not val:
            self.place_msg.set("Nothing found. Try just the town name, or a nearby bigger town.")
            return
        self.places = val
        self.place_box["values"] = [p["label"] for p in val]
        self.place_box.current(0)
        self._picked_place()

    def _picked_place(self) -> None:
        self.place = self.places[self.place_box.current()]
        self.place_msg.set(f"Set to {self.place['label']}. Pick another from the list if that's not it.")

    def _clear_place(self) -> None:
        self.place = None
        self.place_box.set("")
        self.place_msg.set("No location: the expected-solar part is off.")

    def _rates_page(self) -> None:
        self._text("rates", 0, "From your electric bill. If your price changes by time of day, use your average.")
        self._field("rates", 1, "import_c", "Price you pay", "¢ per kWh", "everything that is charged per kWh, added up")
        self._field("rates", 2, "export_c", "Credit for solar you send back", "¢ per kWh", "same as the price if you have full net metering; 0 if none")
        self._field("rates", 3, "fixed_solar", "Fixed charge now", "$ per month")
        self._field("rates", 4, "fixed_plain", "Fixed charge without solar", "$ per month", "blank if it's the same")
        self._field("rates", 5, "tax_pct", "Tax on the bill", "%", "blank if none")
        self._field("rates", 6, "rates_from", "Prices in effect since", "", "blank = since your solar started")
        self._text("rates", 7, "When your price changes, come back, enter the new price and the date it started. Older days "
                               "keep the old price.", small=True)

    def _cost_page(self) -> None:
        self._text("cost", 0, "Needed for payback. Enter what you really paid, after tax credits and rebates.")
        self._field("cost", 1, "solar_cost", "Solar, installed", "$", "panels, inverter and labor")
        self._field("cost", 2, "battery_cost", "Battery", "$", "blank if none, or if it's in the number above")
        self._field("cost", 3, "battery_date", "Battery running since", "", "blank if the same as the solar")
        self._field("cost", 4, "est_per_year", "Savings per year before the data", "$", "only if your solar is older than EG4's data; your best guess")
        self._field("cost", 5, "cd_pct", "Bank CD rate to compare with", "%", "blank to skip")

    # Buttons

    def _index(self) -> int:
        return self.book.index(self.book.select())

    def _buttons(self) -> None:
        i = self._index()
        self.back.state(["disabled" if i == 0 else "!disabled"])
        self.next.state(["disabled" if i == len(PAGES) - 1 else "!disabled"])
        self.done.state(["disabled" if self.first_time and i < len(PAGES) - 1 else "!disabled"])

    def _step(self, by: int) -> None:
        self.book.select(min(max(self._index() + by, 0), len(PAGES) - 1))

    def collect(self) -> dict[str, Any]:
        rows = [{k: v.get().strip() for k, v in r.items()} for r in self.rows]
        while rows and not any(rows[-1].values()):
            rows.pop()
        return {**self.form, **{k: v.get().strip() for k, v in self.vars.items()}, "arrays": rows, "place": self.place}

    def _save(self) -> None:
        try:
            system, rates = settings.from_form(self.collect(), self.system, self.rates)
            settings.save(system, rates)
        except settings.FormError as err:
            self.book.select([k for k, _t in PAGES].index(err.problems[0][0]))
            messagebox.showwarning("Almost there", "\n\n".join(m for _p, m in err.problems), parent=self.win)
            return
        except settings.Busy:
            messagebox.showwarning("Download running", "A download is running. Wait for it to finish, then save again.", parent=self.win)
            return
        if self.creds:
            login.save(*self.creds)
            self.creds = None
        self.pw.set("")
        self.saved = True
        self.win.destroy()


def show(parent: tk.Tk, first_time: bool) -> bool:
    """Open the window and wait. True when something was saved."""
    w = SetupWindow(parent, first_time)
    parent.wait_window(w.win)
    return w.saved
