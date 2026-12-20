"""Desktop entry point for installing supported game translations."""
from pathlib import Path
import os
import tempfile
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from csv_translation import write_csv_atomic
from game_installation import detect_installation
from interface_language import tr
from nephelym_install import NephelymLocale
from unreal_install import UnrealLocale


def show_installer(parent, open_csv, reviewed_rows, language, initial_folder=""):
    window = tk.Toplevel(parent)
    window.title(tr("ui.install.title"))
    window.transient(parent)
    body = ttk.Frame(window, padding=16)
    body.pack(fill="both", expand=True)
    body.columnconfigure(0, weight=1)
    path = tk.StringVar(value=initial_folder)
    code = tk.StringVar(value=language)
    message = tk.StringVar()
    component = tk.StringVar()
    method = tk.StringVar()
    choices = {}

    def browse():
        folder = filedialog.askdirectory(parent=window, title=tr("Carpeta del juego"))
        if folder:
            path.set(folder)
            refresh()

    ttk.Label(body, text=tr("Carpeta del juego")).grid(column=0, row=0, sticky="w")
    folder_entry = ttk.Entry(body, textvariable=path, width=58)
    folder_entry.grid(column=0, row=1, sticky="ew", padx=(0, 8))
    ttk.Button(body, text=tr("Elegir carpeta…"), command=browse).grid(column=1, row=1)
    ttk.Label(body, textvariable=method, wraplength=520).grid(column=0, columnspan=2, row=3, sticky="w", pady=8)

    editable = ttk.Frame(body)
    editable.grid(column=0, columnspan=2, row=4, sticky="ew")
    editable.columnconfigure(0, weight=1)
    ttk.Label(editable, text=tr("ui.install.mod")).grid(column=0, row=0, sticky="w")
    picker = ttk.Combobox(editable, textvariable=component, state="readonly")
    picker.grid(column=0, row=1, sticky="ew", pady=(0, 8))
    ttk.Label(editable, text=tr("ui.install.language")).grid(column=0, row=2, sticky="w")
    locale_code = ttk.Entry(editable, textvariable=code, width=14)
    locale_code.grid(column=0, row=3, sticky="w")
    ttk.Label(body, textvariable=message, wraplength=520).grid(column=0, columnspan=2, row=5, sticky="w", pady=12)

    def detected_folder():
        folder = path.get().strip()
        if not folder:
            raise ValueError("ui.install.choose_folder")
        return detect_installation(folder)

    def target(current=None):
        current = current or detected_folder()
        if current.method == "unreal":
            return UnrealLocale(current.components[0])
        if current.method == "nephelym":
            return NephelymLocale(path.get().strip())
        return current.editable_locale(choices.get(component.get()), code.get().strip().replace("-", "_"))

    def refresh(_event=None):
        method.set("")
        message.set("")
        editable.grid_remove()
        for button in buttons:
            button.state(["disabled"])
        try:
            current = detected_folder()
            if current.method != "luanti_tr":
                choices.clear()
                component.set("")
                if current.method in ("nephelym", "unreal"):
                    method.set(tr("ui.install." + current.method))
                    _, install, restore, reason = target(current).actions()
                    if install or restore:
                        buttons[1 if install else 2].state(["!disabled"])
                    hint = "ui.install.unreal_csv" if current.method == "unreal" else "ui.install.review"
                    message.set(tr(hint if install else reason))
                elif current.method == "unreal_pending":
                    message.set(tr("ui.install.unreal_pending"))
                else:
                    message.set(tr("ui.install.unknown"))
                return
            method.set(tr("ui.install.luanti_method"))
            if not current.components:
                message.set(tr("ui.install.no_mods"))
                return
            root = Path(path.get().strip()).expanduser().resolve()
            choices.clear()
            choices.update({candidate.relative_to(root).as_posix() if candidate != root else candidate.name: candidate
                            for candidate in current.components})
            picker.configure(values=tuple(choices))
            if component.get() not in choices:
                component.set(next(iter(choices)) if len(choices) == 1 else "")
            editable.grid()
            if not component.get():
                message.set(tr("ui.install.choose_mod"))
                return
            catalog, install, restore, reason = current.editable_locale(
                choices[component.get()], code.get().strip().replace("-", "_")
            ).actions()
            for button, available in zip(buttons, (catalog, install, restore)):
                if available:
                    button.state(["!disabled"])
            message.set(tr(reason or ("ui.install.has_backup" if restore else "ui.install.support")))
        except (OSError, ValueError, RuntimeError) as exc:
            message.set(tr(str(exc)))

    def prepare():
        adapter = target()
        rows = adapter.catalog()
        file = filedialog.asksaveasfilename(parent=window, title=tr("ui.install.prepare"),
                                           initialfile=f"{adapter.domain}.{adapter.language}.csv",
                                           defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if file:
            destination = Path(file)
            with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
                staged = Path(directory) / destination.name
                write_csv_atomic(staged, rows)
                try:
                    os.link(staged, destination)
                except FileExistsError:
                    raise ValueError(tr("Elegí un nombre nuevo. El editor nunca sobrescribe archivos.")) from None
            open_csv(file)
            message.set(tr("ui.install.prepared"))

    def install():
        adapter = target()
        rows = reviewed_rows()
        if rows is None:
            message.set(tr("ui.install.review"))
            return
        verified_path = str(adapter.target)
        if not messagebox.askokcancel(tr("ui.install.apply"), tr("ui.install.confirm", path=verified_path), parent=window):
            return
        count = adapter.install(rows)
        refresh()
        message.set(tr("ui.install.done", count=count))

    def restore():
        adapter = target()
        if messagebox.askokcancel(tr("ui.install.restore"), tr("ui.install.confirm", path=str(adapter.target)),
                                 parent=window):
            restored = adapter.restore()
            refresh()
            message.set(tr("ui.install.restored" if restored else "ui.install.none"))

    def run(action):
        try:
            action()
        except (OSError, ValueError, RuntimeError) as exc:
            messagebox.showerror(tr("ui.install.title"), tr(str(exc)), parent=window)

    actions = ttk.Frame(body)
    actions.grid(column=0, columnspan=2, row=6, sticky="w")
    buttons = []
    for label, action in (("ui.install.prepare", prepare), ("ui.install.apply", install),
                          ("ui.install.restore", restore)):
        button = ttk.Button(actions, text=tr(label), command=lambda call=action: run(call))
        button.pack(side="left", padx=(0, 7))
        buttons.append(button)
    for entry in (folder_entry, locale_code):
        entry.bind("<Return>", refresh)
        entry.bind("<FocusOut>", refresh)
    picker.bind("<<ComboboxSelected>>", refresh)
    ttk.Button(body, text=tr("ui.install.detect"), command=refresh).grid(column=0, row=2, sticky="w", pady=(8, 0))
    refresh()
    return window
