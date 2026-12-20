"""LingoForge: espacio de revisión local para el CSV de traducciones."""
from __future__ import annotations

import argparse
import codecs
import csv
import os
import tempfile
from collections import Counter
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from csv_translation import CSV_FIELDS, detect_delimiter, file_sha256, read_csv_rows
from game_translation_window import GameTranslationWindow
from install_window import show_installer
from interface_language import (
    activate_language, choose_language, is_right_to_left, load_preference, save_preference, tr, windows_language,
)
from text_sections import section
from translator_config import load_config
from variable_protection import variables_signature


class Review:
    def __init__(self, path, patterns=()):
        self.source = Path(path).resolve(strict=True)
        self.signature = file_sha256(self.source)
        self.rows = read_csv_rows(self.source)
        self.delimiter = detect_delimiter(self.source)
        with self.source.open(encoding="utf-8-sig", newline="") as handle:
            self.header = next(csv.reader(handle, delimiter=self.delimiter))
        self.patterns = patterns
        self.edits = {}
        self.previews = {}
        self.repeated = Counter(row.key for row in self.rows)

    def text(self, i):
        return self.edits.get(i, self.rows[i].data["traduccion"])

    def diff(self, i, text):
        expected = variables_signature(self.rows[i].data["original"], self.patterns)
        actual = variables_signature(text, self.patterns)
        return (expected - actual, actual - expected)

    def status(self, i):
        data = self.rows[i].data
        text = self.text(i)
        if i not in self.previews:
            missing, extra = self.diff(i, text)
            if text.strip() and (missing or extra):
                label = "Advertencia"
            elif i in self.edits:
                label = "Editada"
            elif data["original"].strip() and (not text.strip() or text in (data["original"], data["localized_actual"])):
                label = "Pendiente"
            else:
                label = "Sin cambios"
            self.previews[i] = label
        return self.previews[i]

    def apply(self, i, text):
        baseline = self.rows[i].data["traduccion"]
        if text != baseline:
            if not text.strip() or any(self.diff(i, text)):
                raise ValueError(tr("Escribí una traducción y conservá las variables del original."))
            self.edits[i] = text
        else:
            self.edits.pop(i, None)
        self.previews.pop(i, None)

    def export(self, target):
        target = Path(target).resolve()
        if target == self.source or target.exists():
            raise ValueError(tr("Elegí un nombre nuevo. El editor nunca sobrescribe archivos."))
        if file_sha256(self.source) != self.signature:
            raise ValueError(tr("El CSV de entrada cambió fuera de LingoForge. Volvé a abrirlo."))
        fd, temp = tempfile.mkstemp(prefix=".lingoforge-", suffix=".tmp", dir=target.parent)
        temp = Path(temp)
        try:
            expected = [dict(row.data, traduccion=self.text(i)) for i, row in enumerate(self.rows)]
            with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle, delimiter=self.delimiter)
                writer.writerow(self.header)
                writer.writerows([[data[k] for k in CSV_FIELDS] for data in expected])
            with temp.open("rb") as handle:
                if handle.read(3) != codecs.BOM_UTF8:
                    raise ValueError("No se pudo verificar la codificación.")
            if [r.data for r in read_csv_rows(temp)] != expected:
                raise ValueError("La verificación de la copia falló.")
            if file_sha256(self.source) != self.signature:
                raise ValueError("El CSV de entrada cambió durante la exportación.")
            if os.name == "nt":
                os.rename(temp, target)  # Windows: falla en vez de sobrescribir.
            else:
                os.link(temp, target)
        finally:
            temp.unlink(missing_ok=True)
        return target


class Editor:
    BG = "#10141c"
    SURFACE = "#1a212d"
    FIELD = "#151b25"
    LINE = "#344253"
    INK = "#edf2f6"
    MUTED = "#acb9c9"
    GOLD = "#ffc77c"
    MINT = "#7cdebc"

    def __init__(self, root):
        self.root = root
        self.review = None
        self.selected = None
        self.exported = {}
        self.visible = []
        self.ignore = False
        self.search_after = None
        self.search = tk.StringVar()
        self.filter = tk.StringVar(value=tr("Todas"))
        self.heading = tk.StringVar(value=tr("Ningún CSV abierto"))
        self.context = tk.StringVar(value=tr("Seleccioná una frase para ver su contexto."))
        self.warning = tk.StringVar()
        self.footer = tk.StringVar(value=tr("Modo local  /  El CSV de entrada nunca se modifica"))
        self.match_count = tk.StringVar(value=tr("Sin filas"))
        self.stats = {name: tk.StringVar(value="—") for name in ("Frases", "Pendientes", "Advertencias", "Editadas")}
        root.title(tr("LingoForge | Mesa de revisión"))
        root.geometry("1240x760")
        root.minsize(900, 620)
        root.configure(bg=self.BG)
        self.setup_styles()

        header = ttk.Frame(root, padding=(22, 14))
        header.pack(fill="x")
        brand = ttk.Frame(header)
        brand.pack(side="left")
        ttk.Label(brand, text="LINGOFORGE", style="Title.TLabel").pack(anchor="w")
        ttk.Label(brand, text=tr("ESTUDIO LOCAL  /  REVISIÓN DE TRADUCCIONES"), style="Muted.TLabel").pack(anchor="w")
        actions = ttk.Frame(header)
        self.translation_window = None
        self.install_window = None
        actions.pack(side="right", pady=4)
        ttk.Button(actions, text=tr("Abrir CSV"), command=self.open).pack(side="left", padx=(0, 8))
        ttk.Button(actions, text=tr("Traducir juego"), command=self.translate_game).pack(side="left", padx=(0, 8))
        ttk.Button(actions, text=tr("ui.install.title"), command=self.manage_installation).pack(side="left", padx=(0, 8))
        ttk.Button(actions, text=tr("ui.language_button"), command=self.change_language).pack(side="left", padx=(0, 8))
        self.export_button = ttk.Button(actions, text=tr("Exportar copia"), command=self.export, style="Accent.TButton")
        self.export_button.pack(side="left")
        self.export_button.state(["disabled"])
        ttk.Separator(root).pack(fill="x", padx=22)
        ttk.Label(root, textvariable=self.heading, style="Muted.TLabel", padding=(22, 6)).pack(fill="x")
        strip = ttk.Frame(root)
        strip.pack(fill="x", padx=22)
        for i, (name, count) in enumerate(self.stats.items()):
            strip.columnconfigure(i, weight=1, uniform="stats")
            card = ttk.Frame(strip, style="Panel.TFrame", padding=(12, 6))
            card.grid(row=0, column=i, sticky="ew", padx=(0, 6 if i < 3 else 0))
            ttk.Label(card, text=tr(name), style="PanelMuted.TLabel").pack(anchor="w")
            ttk.Label(card, textvariable=count, style="Number.TLabel").pack(anchor="w")

        body = ttk.Panedwindow(root, orient="horizontal")
        body.pack(fill="both", expand=True, padx=22, pady=10)
        left = ttk.Frame(body, style="Panel.TFrame", padding=12)
        right = ttk.Frame(body, style="Panel.TFrame", padding=12)
        body.add(left, weight=6)
        body.add(right, weight=5)
        left.bind("<Configure>", lambda e: self.size_columns(e.width))

        table_title = ttk.Frame(left, style="Panel.TFrame")
        table_title.pack(fill="x")
        ttk.Label(table_title, text=tr("Catálogo de frases"), style="Section.TLabel").pack(side="left")
        ttk.Label(table_title, textvariable=self.match_count, style="PanelMuted.TLabel").pack(side="right")
        searchbar = ttk.Frame(left, style="Panel.TFrame")
        searchbar.pack(fill="x", pady=(8, 6))
        ttk.Label(searchbar, text=tr("Buscar"), style="PanelMuted.TLabel").pack(side="left", padx=(0, 6))
        self.search_box = ttk.Entry(searchbar, textvariable=self.search)
        self.search_box.pack(side="left", fill="x", expand=True, padx=(0, 5))
        ttk.Button(searchbar, text=tr("Limpiar"), command=lambda: self.search.set("")).pack(side="left", padx=(0, 5))
        filters = ("Todas", "Pendientes", "Advertencias", "Editadas", "ui.coverage.controls")
        self.filter_labels = {tr(label): label for label in filters}
        options = ttk.Combobox(searchbar, state="readonly", width=24, textvariable=self.filter,
                               values=tuple(self.filter_labels))
        options.pack(side="right")
        options.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        self.search.trace_add("write", lambda *_: self.queue_search())

        table = ttk.Frame(left, style="Panel.TFrame")
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table, columns=("source", "target", "status"), show="headings", selectmode="browse")
        for column, title, width, minimum in (
            ("source", tr("Original"), 230, 110), ("target", tr("Traducción"), 195, 95), ("status", tr("Estado"), 108, 105)
        ):
            self.tree.heading(column, text=title, anchor="e" if is_right_to_left() else "center")
            self.tree.column(column, width=width, minwidth=minimum, stretch=False)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(table, command=self.tree.yview)
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.tag_configure("stripe", background=self.SURFACE)
        self.tree.tag_configure("Advertencia", foreground=self.GOLD)
        self.tree.tag_configure("Editada", foreground=self.MINT)
        self.tree.tag_configure("Pendiente", foreground=self.MUTED)
        self.tree.bind("<<TreeviewSelect>>", self.pick)
        self.empty = ttk.Label(table, text=tr("Abrí un CSV para empezar."), style="Muted.TLabel")
        self.empty.place(relx=.5, rely=.45, anchor="center")

        ttk.Label(right, text=tr("Inspector de frase"), style="Section.TLabel").pack(fill="x")
        info = ttk.Label(right, textvariable=self.context, wraplength=410, style="PanelMuted.TLabel")
        info.pack(fill="x", pady=(4, 7))
        self.context_label = info
        ttk.Label(right, text=tr("Original  /  solo lectura"), style="PanelMuted.TLabel").pack(fill="x")
        self.original = self.textbox(right, 3)
        self.original.configure(state="disabled")
        ttk.Label(right, text=tr("Traducción editable"), style="PanelMuted.TLabel", padding=(0, 5, 0, 0)).pack(fill="x")
        self.translation = self.textbox(right, 4)
        self.translation.configure(state="disabled")
        self.translation.bind("<<Modified>>", self.changed)
        self.validation = ttk.Label(right, textvariable=self.warning, style="PanelMuted.TLabel", wraplength=410)
        self.validation.pack(fill="x", pady=5)
        right.bind("<Configure>", lambda e: self.wrap_inspector(e.width))

        controls = ttk.Frame(right, style="Panel.TFrame")
        controls.pack(fill="x")
        self.fix_button = ttk.Button(controls, text=tr("Insertar variables"), command=self.insert_missing)
        self.fix_button.pack(side="left")
        self.fix_button.state(["disabled"])
        self.next_button = ttk.Button(controls, text=tr("Guardar y siguiente"), command=self.next, style="Accent.TButton")
        self.next_button.pack(side="right")
        self.next_button.state(["disabled"])

        status = ttk.Frame(root, padding=(22, 0, 22, 9))
        status.pack(fill="x")
        ttk.Label(status, textvariable=self.footer, style="Muted.TLabel").pack(side="left", fill="x", expand=True)
        ttk.Label(status, text=tr("Ctrl+F Buscar   Ctrl+S Exportar   Ctrl+Enter Siguiente"), style="Muted.TLabel").pack(side="right")
        root.bind("<Control-o>", lambda _: self.shortcut(self.open))
        root.bind("<Control-f>", lambda _: self.shortcut(self.focus_search))
        root.bind("<Control-s>", lambda _: self.shortcut(self.export))
        root.bind("<Control-Return>", lambda _: self.shortcut(self.next))
        root.protocol("WM_DELETE_WINDOW", self.close)

    def size_columns(self, width):
        if hasattr(self, "tree"):
            available = max(215, width - 154)
            self.tree.column("source", width=max(110, round(available * .53)))
            self.tree.column("target", width=max(95, round(available * .47)))

    def wrap_inspector(self, width):
        for label in (self.context_label, self.validation):
            label.configure(wraplength=max(220, width - 25))

    def focus_search(self):
        self.search_box.focus_set()
        self.search_box.selection_range(0, "end")

    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", background=self.BG, foreground=self.INK, font=("Segoe UI", 10))
        style.configure("Title.TLabel", foreground=self.GOLD, font=("Segoe UI", 22, "bold"))
        style.configure("Muted.TLabel", foreground=self.MUTED)
        style.configure("Panel.TFrame", background=self.SURFACE)
        style.configure("PanelMuted.TLabel", background=self.SURFACE, foreground=self.MUTED)
        style.configure("Warning.TLabel", background=self.SURFACE, foreground=self.GOLD)
        style.configure("Valid.TLabel", background=self.SURFACE, foreground=self.MINT)
        style.configure("Section.TLabel", background=self.SURFACE, font=("Segoe UI", 12, "bold"))
        style.configure("Number.TLabel", background=self.SURFACE, font=("Segoe UI", 16, "bold"))
        style.configure("TButton", padding=(8, 5), background="#273344", bordercolor=self.LINE, focuscolor=self.GOLD)
        style.map("TButton", background=[("disabled", self.SURFACE), ("active", self.LINE)],
                  foreground=[("disabled", self.MUTED)])
        style.configure("Accent.TButton", background=self.GOLD, foreground=self.BG, bordercolor=self.GOLD)
        style.map("Accent.TButton", background=[("disabled", self.LINE), ("active", "#ffdfa9")],
                  foreground=[("disabled", self.MUTED), ("active", self.BG)])
        style.configure("TEntry", fieldbackground=self.FIELD, insertcolor=self.INK, bordercolor=self.LINE,
                        padding=(6, 5))
        style.configure("TCombobox", fieldbackground=self.FIELD, arrowcolor=self.INK, padding=(3, 4))
        style.map("TCombobox", fieldbackground=[("readonly", self.FIELD)], foreground=[("readonly", self.INK)])
        self.root.option_add("*TCombobox*Listbox.background", self.FIELD)
        self.root.option_add("*TCombobox*Listbox.foreground", self.INK)
        style.configure("Treeview", fieldbackground=self.FIELD, background=self.FIELD,
                        foreground=self.INK, rowheight=30, bordercolor=self.LINE)
        style.configure("Treeview.Heading", background="#273344", foreground=self.INK, padding=5,
                        font=("Segoe UI", 10, "bold"))
        style.map("Treeview", background=[("selected", "#4e3b27")], foreground=[("selected", "#fff2dc")])
        style.configure("TSeparator", background=self.LINE)
        style.configure("TPanedwindow", background=self.BG, sashwidth=9)

    def textbox(self, parent, height):
        frame = ttk.Frame(parent, style="Panel.TFrame")
        frame.pack(fill="both", expand=True)
        box = tk.Text(frame, height=height, wrap="word", undo=True, background=self.FIELD,
                      foreground=self.INK, insertbackground=self.GOLD, font=("Segoe UI", 11),
                      relief="flat", highlightthickness=1, highlightbackground=self.LINE,
                      highlightcolor=self.GOLD, padx=10, pady=7)
        sb = ttk.Scrollbar(frame, command=box.yview)
        box.configure(yscrollcommand=sb.set)
        box.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return box

    @staticmethod
    def shortcut(action):
        action()
        return "break"

    def queue_search(self):
        if self.search_after is not None:
            self.root.after_cancel(self.search_after)
        self.search_after = self.root.after(140, self.refresh)

    def refresh(self):
        self.search_after = None
        if self.review is None:
            return
        needle = self.search.get().strip().casefold()
        selected_filter = self.filter_labels.get(self.filter.get())
        wanted = {"Pendientes": "Pendiente", "Advertencias": "Advertencia",
                  "Editadas": "Editada"}.get(selected_filter)
        self.visible = [
            i for i, row in enumerate(self.review.rows)
            if (wanted is None or self.review.status(i) == wanted)
            and (selected_filter != "ui.coverage.controls" or section(row.data) == "controls")
            and (not needle or any(needle in value.casefold() for value in
                                   (*row.data.values(), self.review.text(i))))
        ]
        self.ignore = True
        self.tree.delete(*self.tree.get_children())
        for position, i in enumerate(self.visible):
            row = self.review.rows[i]
            original = " ".join(row.data["original"].split())
            translation = " ".join(self.review.text(i).split())
            state = self.review.status(i)
            tags = ("stripe", state) if position % 2 else (state,)
            self.tree.insert("", "end", iid=str(i), values=(original[:140], translation[:140], tr(state)), tags=tags)
        if self.visible:
            self.empty.place_forget()
        else:
            self.empty.configure(text=tr("No hay coincidencias. Probá con otro filtro o búsqueda."))
            self.empty.place(relx=.5, rely=.45, anchor="center")
        if self.selected in self.visible:
            self.highlight(self.selected)
        self.ignore = False
        all_count = len(self.review.rows)
        counts = Counter(self.review.status(i) for i in range(all_count))
        self.match_count.set(tr("ui.rows", visible=f"{len(self.visible):,}", total=f"{all_count:,}"))
        self.heading.set(tr("ui.file", name=self.review.source.name))
        for name, count in (("Frases", all_count), ("Pendientes", counts["Pendiente"]),
                            ("Advertencias", counts["Advertencia"]), ("Editadas", len(self.review.edits))):
            self.stats[name].set(f"{count:,}")

    def highlight(self, i):
        if self.tree.exists(str(i)):
            self.tree.selection_set(str(i))
            self.tree.focus(str(i))
            self.tree.see(str(i))

    def fill(self, box, text, readonly=False):
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box.edit_reset()
        box.edit_modified(False)
        if readonly:
            box.configure(state="disabled")

    def select(self, index):
        self.selected = index
        self.next_button.state(["disabled"] if index is None else ["!disabled"])
        if index is None:
            self.fix_button.state(["disabled"])
            self.context.set(tr("Seleccioná una frase para ver su ubicación."))
            self.fill(self.original, "", True)
            self.fill(self.translation, "", True)
            self.warning.set("")
            return
        row = self.review.rows[index]
        d = row.data
        context = "   ·   ".join(x for x in (d["archivo"], d["ruta_json"], d["namespace"], d["key"]) if x)
        duplicate = "   ·   " + tr("ui.duplicate") if self.review.repeated[row.key] > 1 else ""
        self.context.set(tr("ui.row", number=row.number) + duplicate + "\n" + context)
        self.fill(self.original, d["original"], True)
        self.fill(self.translation, self.review.text(index))
        self.validate()

    def draft(self):
        return self.translation.get("1.0", "end-1c")

    def changed(self, _):
        if self.translation.edit_modified():
            self.translation.edit_modified(False)
            self.validate()

    def validate(self):
        if self.selected is None:
            return
        missing, extra = self.review.diff(self.selected, self.draft())
        def label(items):
            return ", ".join(f"{token} ×{count}" if count > 1 else token for token, count in items.items())
        labels = ([tr("ui.missing", items=label(missing))] if missing else []) + (
            [tr("ui.extra", items=label(extra))] if extra else []
        )
        self.warning.set("   ·   ".join(labels) if labels else tr("Variables correctas"))
        self.validation.configure(style="Warning.TLabel" if labels else "Valid.TLabel")
        self.fix_button.state(["!disabled"] if missing else ["disabled"])

    def insert_missing(self):
        if self.selected is None:
            return
        missing, _ = self.review.diff(self.selected, self.draft())
        tokens = " ".join(missing.elements())
        if tokens:
            self.translation.insert("insert", tokens)
            self.translation.focus_set()
            self.validate()

    def commit(self):
        if self.selected is None or self.draft() == self.review.text(self.selected):
            return True
        try:
            self.review.apply(self.selected, self.draft())
        except ValueError as exc:
            messagebox.showwarning(tr("Revisá esta frase"), tr(str(exc)), parent=self.root)
            return False
        self.footer.set(tr("Cambios en sesión  /  Exportá una copia para guardarlos en disco"))
        return True

    def pick(self, _):
        items = self.tree.selection()
        if self.ignore or not items:
            return
        index = int(items[0])
        if index == self.selected:
            return
        if self.commit():
            self.select(index)
            self.refresh()
        else:
            self.highlight(self.selected)

    def next(self):
        if self.selected is None:
            return
        later = [i for i in self.visible if i > self.selected]
        if self.commit():
            if later:
                self.select(later[0])
                self.translation.focus_set()
            self.refresh()

    def dirty(self):
        return self.review is not None and (self.review.edits != self.exported or
            (self.selected is not None and self.draft() != self.review.text(self.selected)))

    def translate_game(self):
        if self.translation_window and self.translation_window.window.winfo_exists():
            self.translation_window.window.lift()
            self.translation_window.window.focus_set()
            return
        try:
            self.translation_window = GameTranslationWindow(self.root, self.open, self.manage_installation)
        except (OSError, ValueError) as exc:
            messagebox.showerror(tr("No se pudo abrir la traducción automática"), tr(str(exc)), parent=self.root)

    def manage_installation(self):
        if self.install_window and self.install_window.winfo_exists():
            self.install_window.lift()
            return

        def reviewed_rows():
            if self.review is None or not self.commit():
                return None
            if file_sha256(self.review.source) != self.review.signature:
                raise ValueError(tr("El CSV de entrada cambió fuera de LingoForge. Volvé a abrirlo."))
            return [dict(row.data, traduccion=self.review.text(i)) for i, row in enumerate(self.review.rows)]

        try:
            language = load_config().target_lang_code.split("-")[0]
        except (OSError, ValueError) as exc:
            messagebox.showerror(tr("ui.install.title"), tr(str(exc)), parent=self.root)
            return
        folder = (self.translation_window.game_folder.get() if self.translation_window
                  and self.translation_window.window.winfo_exists() else "")
        self.install_window = show_installer(self.root, self.open, reviewed_rows, language, initial_folder=folder)

    def allow_discard(self):
        return not self.dirty() or messagebox.askyesno(
            tr("Hay cambios sin exportar"), tr("¿Descartar los cambios de esta sesión?"), parent=self.root)

    def open(self, path=None):
        if not self.allow_discard():
            return
        if path is None:
            path = filedialog.askopenfilename(parent=self.root, title=tr("Abrir CSV"), filetypes=[("CSV", "*.csv")])
        if not path:
            return
        try:
            new = Review(path, load_config().extra_protect_patterns)
        except (OSError, ValueError, RuntimeError, csv.Error) as exc:
            messagebox.showerror(tr("No se pudo abrir el CSV"), tr(str(exc)), parent=self.root)
            return
        except Exception as exc:
            messagebox.showerror(tr("No se pudo abrir el CSV"), tr(str(exc)), parent=self.root)
            return
        self.review = new
        self.export_button.state(["!disabled"])
        self.exported = {}
        self.filter.set(tr("Todas"))
        self.search.set("")
        self.select(0 if new.rows else None)
        self.footer.set(tr("Modo local  /  El CSV de entrada nunca se modifica"))
        self.refresh()

    def export(self):
        if self.review is None or not self.commit():
            return
        self.refresh()
        source = self.review.source
        target = filedialog.asksaveasfilename(
            parent=self.root, title=tr("Exportar una copia nueva"),
            initialdir=str(source.parent), initialfile=f"{source.stem}_revisado.csv",
            defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if not target:
            return
        try:
            output = self.review.export(target)
        except (OSError, ValueError) as exc:
            messagebox.showerror(tr("No se exportó"), tr(str(exc)), parent=self.root)
            return
        self.exported = dict(self.review.edits)
        self.footer.set(tr("ui.export_status", name=output.name))
        messagebox.showinfo(tr("Copia exportada"), f"{output}\n\n" + tr("El archivo original sigue intacto."),
                            parent=self.root)

    def change_language(self):
        preference = choose_language(self.root, load_preference(), windows_language())
        if preference is None:
            return
        try:
            save_preference(preference)
        except OSError:
            messagebox.showerror(tr("ui.language"), tr("ui.save_error"), parent=self.root)
        else:
            messagebox.showinfo(tr("ui.language"), tr("ui.restart"), parent=self.root)

    def close(self):
        if (self.translation_window and self.translation_window.window.winfo_exists()
                and self.translation_window.running):
            self.translation_window.pause()
            self.translation_window.window.lift()
            return
        if self.allow_discard():
            self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description="Editor local de traducciones LingoForge")
    parser.add_argument("csv_path", nargs="?", help="Ruta al CSV de siete columnas")
    args = parser.parse_args()
    root = tk.Tk()
    detected = windows_language()
    preference = load_preference()
    if preference is None:
        root.withdraw()
        preference = choose_language(root, None, detected)
        if preference is None:
            root.destroy()
            return
        try:
            save_preference(preference)
        except OSError:
            activate_language(preference, detected)
            messagebox.showerror(tr("ui.language"), tr("ui.save_error"), parent=root)
        root.deiconify()
    activate_language(preference, detected)
    editor = Editor(root)
    if args.csv_path:
        root.after_idle(lambda: editor.open(args.csv_path))
    root.mainloop()


if __name__ == "__main__":
    main()
