"""The EG4 login, kept in Windows Credential Manager through `keyring`. Never written to a file, log or argv."""
from __future__ import annotations

import keyring
from keyring.errors import KeyringError

SERVICE = "Solar Scorecard for EG4"
_ACCOUNT_KEY = "__account__"


def get() -> tuple[str, str] | None:
    try:
        user = keyring.get_password(SERVICE, _ACCOUNT_KEY)
        if not user:
            return None
        pw = keyring.get_password(SERVICE, user)
    except KeyringError:
        return None
    return (user, pw) if pw else None


def save(user: str, password: str) -> None:
    old = get()
    keyring.set_password(SERVICE, _ACCOUNT_KEY, user)
    keyring.set_password(SERVICE, user, password)
    if old and old[0] != user:
        try:
            keyring.delete_password(SERVICE, old[0])
        except KeyringError:
            pass


def clear() -> bool:
    found = False
    try:
        user = keyring.get_password(SERVICE, _ACCOUNT_KEY)
        if user:
            keyring.delete_password(SERVICE, user)
            found = True
        keyring.delete_password(SERVICE, _ACCOUNT_KEY)
    except KeyringError:
        pass
    return found


def prompt_gui(parent=None, message: str = "") -> bool:
    """A small Tk dialog for the account name and password. Returns True when a login was saved."""
    import tkinter as tk
    from tkinter import ttk

    own = parent is None
    root = tk.Tk() if own else tk.Toplevel(parent)
    root.title("EG4 login")
    root.resizable(False, False)
    frm = ttk.Frame(root, padding=16)
    frm.grid()
    text = message or ("Enter your EG4 Monitor Center login once. It is saved in Windows Credential Manager "
                       "and used only to download your inverter history.")
    ttk.Label(frm, text=text, wraplength=340, justify="left").grid(column=0, row=0, columnspan=2, pady=(0, 10))
    ttk.Label(frm, text="Login name").grid(column=0, row=1, sticky="w")
    user_var, pw_var = tk.StringVar(value=(get() or ("", ""))[0]), tk.StringVar()
    e_user = ttk.Entry(frm, textvariable=user_var, width=32)
    e_user.grid(column=1, row=1, pady=3)
    ttk.Label(frm, text="Password").grid(column=0, row=2, sticky="w")
    e_pw = ttk.Entry(frm, textvariable=pw_var, show="•", width=32)
    e_pw.grid(column=1, row=2, pady=3)
    result = {"ok": False}

    def ok(_event=None):
        if user_var.get().strip() and pw_var.get():
            save(user_var.get().strip(), pw_var.get())
            result["ok"] = True
        pw_var.set("")
        root.destroy()

    btns = ttk.Frame(frm)
    btns.grid(column=0, row=3, columnspan=2, pady=(12, 0), sticky="e")
    ttk.Button(btns, text="Cancel", command=root.destroy).grid(column=0, row=0, padx=4)
    ttk.Button(btns, text="Save", command=ok).grid(column=1, row=0)
    root.bind("<Return>", ok)
    (e_pw if user_var.get() else e_user).focus_set()
    root.attributes("-topmost", True)
    if own:
        root.mainloop()
    else:
        root.grab_set()
        parent.wait_window(root)
    return result["ok"]
