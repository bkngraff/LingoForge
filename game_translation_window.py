"""Panel de traducción automática dentro del editor LingoForge."""
from __future__ import annotations

import os
import queue
import threading
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from csv_translation import CsvFormatError
from game_scanner import discover_steam_games, unreal_localization
from game_translation import GameTranslationError, ScanCancelled, profiles_for, translate_game
from interface_language import LANGUAGES, is_right_to_left, tr
from language_profiles import ORIGINAL
from text_translator import ollama_client
from translator_config import load_config


ENGINES = {
    "Ollama · modelo local": ("ollama", ""),
    "Google Cloud Translation": ("google", "LINGOFORGE_GOOGLE_API_KEY"),
    "DeepL": ("deepl", "LINGOFORGE_DEEPL_API_KEY"),
}


def _duration(seconds):
    return str(timedelta(seconds=max(0, round(seconds))))


class GameTranslationWindow:
    def __init__(self, parent, open_result, manage_installation=None):
        self.config = load_config()
        self.window = tk.Toplevel(parent)
        self.window.title(tr("LingoForge | Traducir juego"))
        self.window.minsize(580, 380)
        self.window.transient(parent)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.open_result = open_result
        self.messages = queue.SimpleQueue()
        self.cancel = threading.Event()
        self.running = False
        self.result = None
        self.started = self.phase_started = self.sample_at = None
        self.done = self.total = None
        self.retoc_path = None
        self.game_folder = tk.StringVar()
        installations = discover_steam_games("Breeders of the Nephelym")
        if len(installations) == 1:
            self.game_folder.set(installations[0].install_path)
        self.profile = tk.StringVar(value=tr(ORIGINAL))
        self.engine_labels = {tr(label): engine for label, engine in ENGINES.items()}
        self.engine = tk.StringVar(value=next(label for label, (provider, _) in self.engine_labels.items()
                                              if provider == self.config.provider))
        self.model = tk.StringVar(value=self.config.model)
        self.api_key = tk.StringVar()
        self.fast_cloud = tk.BooleanVar(value=False)
        self.key_label = tk.StringVar()
        self.provider_note = tk.StringVar()
        self.phase = tk.StringVar(value=tr("Elegí la carpeta de instalación del juego."))
        self.coverage = tk.StringVar()
        self.choose_after_scan = False
        self.metrics = tk.StringVar()

        body = ttk.Frame(self.window, padding=16)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        ttk.Label(body, text=tr("Carpeta del juego")).grid(row=0, column=0, sticky="w")
        self.folder_entry = ttk.Entry(body, textvariable=self.game_folder)
        self.folder_entry.grid(row=1, column=0, columnspan=2, sticky="ew", padx=(0, 8))
        self.folder_button = ttk.Button(body, text=tr("Elegir carpeta…"), command=self.choose_folder)
        self.folder_button.grid(row=1, column=2, sticky="ew")
        ttk.Label(body, text=tr("Motor de traducción")).grid(row=2, column=0, sticky="w", pady=(12, 0))
        self.engines = ttk.Combobox(body, textvariable=self.engine, values=tuple(self.engine_labels), state="readonly")
        self.engines.grid(row=3, column=0, columnspan=3, sticky="ew")
        self.engines.bind("<<ComboboxSelected>>", self.refresh_engine)
        ttk.Label(body, textvariable=self.key_label).grid(row=4, column=0, sticky="w", pady=(8, 0))
        self.models = ttk.Combobox(body, textvariable=self.model)
        self.models.grid(row=5, column=0, columnspan=3, sticky="ew")
        self.secret = ttk.Entry(body, textvariable=self.api_key, show="•")
        self.secret.grid(row=5, column=0, columnspan=3, sticky="ew")
        engine_options = ttk.Frame(body)
        engine_options.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(5, 12))
        ttk.Label(engine_options, textvariable=self.provider_note, wraplength=540).pack(anchor="w")
        self.fast_checkbox = ttk.Checkbutton(engine_options, text=tr("ui.cloud.fast"), variable=self.fast_cloud)
        self.fast_checkbox.pack(anchor="w", pady=(4, 0))

        ttk.Label(body, textvariable=self.phase, wraplength=540).grid(row=7, column=0, columnspan=3, sticky="w")
        self.progress = ttk.Progressbar(body, maximum=100)
        self.progress.grid(row=8, column=0, columnspan=3, sticky="ew", pady=(6, 4))
        ttk.Label(body, textvariable=self.metrics, wraplength=540).grid(row=9, column=0, columnspan=3, sticky="w")

        actions = ttk.Frame(body)
        actions.grid(row=10, column=0, columnspan=3, sticky="ew", pady=(14, 0))
        self.start_button = ttk.Button(actions, text=tr("ui.coverage.choose"), command=self.choose_sections)
        self.start_button.pack(side="left")
        self.pause_button = ttk.Button(actions, text=tr("Pausar"), command=self.pause, state="disabled")
        self.pause_button.pack(side="left", padx=6)
        self.open_button = ttk.Button(actions, text=tr("Abrir resultado"), command=self.review, state="disabled")
        self.open_button.pack(side="left")
        self.tool_button = ttk.Button(actions, text=tr("Ubicar retoc…"), command=self.choose_tool)
        self.tool_button.pack(side="right")
        profiles = ttk.LabelFrame(body, text=tr("Perfiles de idioma en LingoForge"), padding=(8, 6))
        profiles.grid(row=11, column=0, columnspan=3, sticky="ew", pady=(16, 0))
        self.profiles = ttk.Combobox(profiles, textvariable=self.profile, state="readonly")
        self.profiles.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 6))
        profiles.columnconfigure(0, weight=1)
        self.profiles.bind("<<ComboboxSelected>>", self.select_profile)
        self.import_button = ttk.Button(profiles, text=tr("Importar CSV…"), command=self.import_profile)
        self.import_button.grid(row=1, column=0, sticky="w")
        self.profile_open_button = ttk.Button(profiles, text=tr("Abrir perfil"), command=self.open_profile)
        self.profile_open_button.grid(row=1, column=1, padx=4)
        self.link_button = ttk.Button(profiles, text=tr("Verificar con el juego"), command=lambda: self.start(fill_missing=False))
        self.link_button.grid(row=1, column=2, padx=4)
        self.original_button = ttk.Button(profiles, text=tr("Volver a Original"), command=self.restore_original)
        self.original_button.grid(row=1, column=3)
        self.analyze_button = ttk.Button(profiles, text=tr("ui.coverage.analyze"),
                                         command=lambda: self.start(fill_missing=False))
        self.analyze_button.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        if manage_installation:
            ttk.Button(profiles, text=tr("ui.install.title"), command=manage_installation).grid(
                row=2, column=2, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Label(profiles, textvariable=self.coverage, wraplength=535).grid(
            row=3, column=0, columnspan=4, sticky="w")
        self.game_folder.trace_add("write", lambda *_: self.refresh_profiles())
        self.refresh_profiles()
        self.refresh_engine()
        self.folder_entry.focus_set()
        self.poll_id = self.window.after(150, self.poll)
        threading.Thread(target=self.load_models, daemon=True).start()

    def load_models(self):
        try:
            self.messages.put(("models", ollama_client(replace(self.config, timeout_seconds=3)).installed_models()))
        except Exception:
            # The selected local model is still editable while Ollama starts.
            pass

    def refresh_engine(self, _event=None):
        provider, credential = self.engine_labels[self.engine.get()]
        self.fast_checkbox.configure(state="disabled" if provider == "ollama" else "normal")
        self.api_key.set("")
        if provider == "ollama":
            self.secret.grid_remove()
            self.models.grid()
            self.key_label.set(tr("Modelo de Ollama"))
            self.provider_note.set(tr("Elegí un modelo instalado en Ollama."))
        else:
            self.models.grid_remove()
            self.secret.grid()
            self.key_label.set(tr("Clave de API"))
            if os.environ.get(credential, "").strip():
                self.api_key.set("")
                self.key_label.set(tr("Clave de API (opcional si ya está configurada)"))
            self.provider_note.set(tr("El servicio recibe el texto con las variables protegidas y puede cobrar por uso."))

    def choose_folder(self):
        path = filedialog.askdirectory(parent=self.window, title=tr("Elegí la carpeta de instalación del juego."))
        if path:
            self.game_folder.set(path)

    def profile_store(self):
        folder = self.game_folder.get().strip().strip('"')
        if not folder:
            raise GameTranslationError(tr("Elegí primero la carpeta de instalación del juego."))
        return profiles_for(folder, self.config)

    def refresh_profiles(self):
        self.coverage.set("")
        folder = self.game_folder.get().strip().strip('"')
        try:
            method = unreal_localization(Path(folder).expanduser().resolve())[0] if folder else "unknown"
        except (OSError, ValueError):
            method = "unknown"
        self.unreal_install_only = method in ("unreal", "unreal_pending")
        if self.unreal_install_only:
            self.phase.set(tr("ui.install." + method))
        elif not self.running:
            self.phase.set(tr("ui.install.nephelym" if method == "nephelym"
                              else "Elegí la carpeta de instalación del juego."))
        if not self.running:
            self.start_button.configure(state="disabled" if self.unreal_install_only else "normal")
        self.result = None
        self.open_button.configure(state="disabled")
        try:
            store = self.profile_store()
            names = store.translations()
            selected = store.selected()
            self.profile.set(tr(ORIGINAL) if selected == ORIGINAL else selected)
        except (OSError, ValueError, GameTranslationError):
            names = {}
            self.profile.set(tr(ORIGINAL))
        self.profiles.configure(values=(tr(ORIGINAL), *names))
        self.profile_buttons()

    def profile_buttons(self):
        self.analyze_button.configure(state="disabled" if self.running or self.unreal_install_only else "normal")
        selected = self.profiles.current() > 0 and not self.running
        for button in (self.profile_open_button, self.link_button, self.original_button):
            button.configure(state="normal" if selected else "disabled")
        self.profiles.configure(state="disabled" if self.running else "readonly")
        self.start_button.configure(state="disabled" if self.running or self.unreal_install_only else "normal")

    def select_profile(self, _event=None):
        self.coverage.set("")
        try:
            self.profile_store().select(ORIGINAL if self.profiles.current() == 0 else self.profile.get())
        except (OSError, ValueError, GameTranslationError) as exc:
            messagebox.showerror(tr("No se pudo seleccionar el perfil"), tr(str(exc)), parent=self.window)
            self.refresh_profiles()
            return
        self.result = None
        self.open_button.configure(state="disabled")
        self.profile_buttons()
        self.phase.set(tr("ui.profile", name=self.profile.get()))

    def restore_original(self):
        self.profiles.current(0)
        self.select_profile()

    def import_profile(self):
        try:
            store = self.profile_store()
            source = filedialog.askopenfilename(parent=self.window, title=tr("Elegir CSV traducido"),
                                                filetypes=[("CSV", "*.csv")])
            if not source:
                return
            name = simpledialog.askstring(tr("Nuevo perfil"), tr("Nombre del idioma o de la versión:"),
                                          initialvalue=LANGUAGES.get(self.config.target_lang_code.split("-")[0],
                                                                     self.config.target_lang), parent=self.window)
            if not name:
                return
            _, count = store.import_csv(name, Path(source))
        except (OSError, ValueError, CsvFormatError, GameTranslationError) as exc:
            messagebox.showerror(tr("No se pudo importar el perfil"), tr(str(exc)), parent=self.window)
            return
        self.refresh_profiles()
        self.result = None
        self.open_button.configure(state="disabled")
        self.phase.set(tr("ui.profile_saved", name=self.profile.get(), count=f"{count:,}"))

    def open_profile(self):
        try:
            self.open_result(self.profile_store().translations()[self.profile.get()])
        except (OSError, ValueError, KeyError, GameTranslationError) as exc:
            messagebox.showerror(tr("No se pudo abrir el perfil"), tr(str(exc)), parent=self.window)

    def choose_tool(self):
        path = filedialog.askopenfilename(parent=self.window, title=tr("Elegir retoc 0.1.5"),
                                          filetypes=[("retoc.exe", "retoc.exe")])
        if path:
            self.retoc_path = path
            if not self.running:
                self.phase.set(tr("Herramienta seleccionada. Ya podés iniciar el escaneo."))

    def choose_sections(self):
        if self.result is None:
            self.start(fill_missing=False, choose_after_scan=True)
            return

        selector = tk.Toplevel(self.window)
        selector.title(tr("ui.coverage.choose"))
        selector.transient(self.window)
        content = ttk.Frame(selector, padding=16)
        content.pack(fill="both", expand=True)
        ttk.Label(content, text=tr("ui.coverage.pick"), wraplength=510).pack(anchor="w", pady=(0, 10))
        choices = {}
        resources = dict(self.result.section_files)
        for name, done, total in self.result.sections:
            label = tr("ui.coverage." + name)
            files = resources.get(name, 0)
            label = tr("ui.coverage.group", group=label, files=files, done=done, total=total)
            checked = tk.BooleanVar(master=selector)
            button = ttk.Checkbutton(content, text=label, variable=checked)
            button.pack(anchor="w", pady=2)
            if total > done:
                choices[name] = checked
            else:
                button.state(["disabled"])

        def toggle_all():
            value = not all(item.get() for item in choices.values())
            for item in choices.values():
                item.set(value)

        def translate_selected():
            selected = {name for name, checkbox in choices.items() if checkbox.get()}
            if selected:
                selector.destroy()
                self.start(selected_sections=selected)

        buttons = ttk.Frame(content)
        buttons.pack(fill="x", pady=(14, 0))
        ttk.Button(buttons, text=tr("ui.coverage.select_all"), command=toggle_all,
                   state="normal" if choices else "disabled").pack(side="left")
        apply = ttk.Button(buttons, text=tr("ui.coverage.translate_selected"), command=translate_selected)
        apply.pack(side="right")
        ttk.Button(buttons, text=tr("ui.coverage.cancel"), command=selector.destroy).pack(side="right", padx=6)

        def update_button(*_):
            apply.configure(state="normal" if any(item.get() for item in choices.values()) else "disabled")

        for choice in choices.values():
            choice.trace_add("write", update_button)
        update_button()
        selector.bind("<Escape>", lambda _: selector.destroy())
        selector.grab_set()
        selector.focus_set()

    def start(self, *, fill_missing=True, selected_sections=None, choose_after_scan=False):
        folder = self.game_folder.get().strip().strip('"')
        provider, credential = self.engine_labels[self.engine.get()]
        fast_cloud = fill_missing and provider != "ollama" and self.fast_cloud.get()
        model = self.model.get().strip()
        key = self.api_key.get().strip() or None
        if not folder or (fill_missing and provider == "ollama" and not model):
            messagebox.showinfo(tr("Faltan datos"), tr("Elegí la carpeta del juego y el motor."), parent=self.window)
            return
        if fill_missing and credential and not (key or os.environ.get(credential, "").strip()):
            messagebox.showinfo(tr("Falta la clave"), tr("Ingresá la clave del motor elegido."), parent=self.window)
            return
        profile_csv = None
        if self.profiles.current() > 0:
            try:
                profile_csv = self.profile_store().translations()[self.profile.get()]
            except (OSError, ValueError, KeyError, GameTranslationError) as exc:
                messagebox.showerror(tr("No se pudo cargar el perfil"), tr(str(exc)), parent=self.window)
                return
        config = replace(self.config, provider=provider, model=model)
        self.running = True
        self.choose_after_scan = choose_after_scan
        self.started = monotonic()
        self.result = None
        self.open_button.configure(state="disabled")
        self.cancel.clear()
        self.coverage.set("")
        self.footer_progress(tr("Analizando la instalación"), None, None, self.started)
        self.set_running(True)
        retoc_path = self.retoc_path

        def work():
            def report(phase, done, total):
                self.messages.put(("progress", (tr(phase), done, total, monotonic())))

            def confirm_start_ollama():
                answer = queue.Queue(maxsize=1)
                self.messages.put(("confirm_start_ollama", answer))
                while not self.cancel.is_set():
                    try:
                        return answer.get(timeout=0.15)
                    except queue.Empty:
                        pass
                return False

            try:
                result = translate_game(
                    folder, config, report=report, cancelled=self.cancel.is_set, retoc_path=retoc_path,
                    google_api_key=key if provider == "google" else None,
                    deepl_api_key=key if provider == "deepl" else None,
                    profile_csv=profile_csv, fill_missing=fill_missing,
                    confirm_start_ollama=confirm_start_ollama,
                    fast_cloud=fast_cloud, selected_sections=selected_sections,
                )
            except ScanCancelled:
                self.messages.put(("paused", None))
            except Exception as exc:
                self.messages.put(("error", str(exc)))
            else:
                self.messages.put(("result", result))

        threading.Thread(target=work, daemon=True).start()

    def set_running(self, running):
        self.running = running
        state = "disabled" if running else "normal"
        for control in (self.start_button, self.folder_button, self.folder_entry, self.models, self.secret,
                        self.tool_button, self.import_button):
            control.configure(state=state)
        self.engines.configure(state="disabled" if running else "readonly")
        provider, _ = self.engine_labels[self.engine.get()]
        self.fast_checkbox.configure(state="disabled" if running or provider == "ollama" else "normal")
        self.pause_button.configure(state="normal" if running else "disabled")
        self.profile_buttons()
        if not running:
            self.progress.stop()

    def footer_progress(self, phase, done, total, at):
        if self.phase.get() != phase:
            self.phase_started = at
        self.done, self.total = done, total
        self.sample_at = at
        self.phase.set(phase)
        if done is None:
            if self.progress.cget("mode") != "indeterminate":
                self.progress.configure(mode="indeterminate")
                self.progress.start(16)
        else:
            self.progress.stop()
            self.progress.configure(mode="determinate", value=100 * done / total if total else 100)

    def poll(self):
        last_progress = None
        while not self.messages.empty():
            kind, data = self.messages.get_nowait()
            if kind == "progress":
                # Preserve phase timing even when a lot of cached rows arrive together.
                if last_progress and (last_progress[0] != data[0] or last_progress[1] == 0):
                    self.footer_progress(*last_progress)
                last_progress = data
                continue
            if kind == "models":
                self.models.configure(values=data)
                continue
            if last_progress:
                self.footer_progress(*last_progress)
                last_progress = None
            if kind == "confirm_start_ollama":
                start_ollama = not self.cancel.is_set() and messagebox.askyesno(
                    tr("Ollama no está iniciado"),
                    tr("El traductor Ollama no está iniciado. ¿Querés iniciarlo y continuar con la traducción?"),
                    parent=self.window,
                )
                data.put(start_ollama)
                continue
            self.set_running(False)
            if kind == "result":
                self.result = data
                self.open_button.configure(state="normal")
                parts = [tr("ui.progress.translated", done=f"{data.translated:,}", total=f"{data.discovered:,}")]
                for key, count in (("pending", data.pending), ("unreadable", data.unreadable),
                                   ("imported", data.imported), ("unmatched", data.unmatched)):
                    if count:
                        parts.append(tr(f"ui.progress.{key}", count=f"{count:,}"))
                self.progress.configure(mode="determinate", value=100 * data.translated / data.discovered if data.discovered else 0)
                result_status = tr("La traducción se pausó") if data.stopped or self.cancel.is_set() else ""
                self.phase.set(" ".join(filter(None, (result_status, " · ".join(parts) + ".", tr("Listo para revisión.")))))
                lines = []
                for name, done, total in data.sections:
                    label = tr("ui.coverage." + name)
                    if total == 0:
                        status = tr("ui.coverage.none")
                    elif done == total:
                        status = tr("ui.coverage.ready", count=total)
                    else:
                        status = tr("ui.coverage.pending", done=done, total=total, pending=total - done)
                    lines.append(f"{label} · {status}")
                if lines:
                    self.coverage.set(tr("ui.coverage.heading") + "\n" + "\n".join(lines))
                if data.stopped and not self.cancel.is_set():
                    messagebox.showinfo(tr("La traducción se pausó"), tr(data.stopped), parent=self.window)
            elif kind == "paused":
                self.phase.set(tr("Proceso pausado. Podés volver a iniciarlo."))
            else:
                self.phase.set(tr("La traducción se detuvo."))
                messagebox.showerror(tr("No se pudo completar la traducción"), tr(data), parent=self.window)
            elapsed = tr("ui.progress.elapsed", time=_duration(monotonic() - self.started))
            if kind == "result" and (data.requests or data.memory_hits):
                rate = (60 * data.engine_translated / data.elapsed) if data.elapsed else 0
                stats = tr("ui.progress.performance", memory=data.memory_hits, requests=data.requests,
                           retries=data.retries, rate=f"{rate:.1f}")
                elapsed += "\n" + stats
                if data.first_translation is not None:
                    elapsed += " · " + tr("ui.progress.first", time=_duration(data.first_translation))
                if data.cloud_throttled:
                    elapsed += "\n" + tr("ui.cloud.throttled")
            self.metrics.set(elapsed)
            offer = kind == "result" and self.choose_after_scan and not self.cancel.is_set()
            self.choose_after_scan = False
            if offer:
                self.window.after_idle(self.choose_sections)
        if last_progress:
            self.footer_progress(*last_progress)
        if self.running:
            message = tr("ui.progress.elapsed", time=_duration(monotonic() - self.started))
            if self.total:
                message = f"{100 * self.done / self.total:.0f}% · {self.done:,}/{self.total:,} · " + message
                if 0 < self.done < self.total and self.phase_started is not None:
                    sample_time = self.sample_at - self.phase_started
                    if sample_time > 0:
                        estimate = sample_time * (self.total - self.done) / self.done
                        remaining = max(0, estimate - (monotonic() - self.sample_at))
                        end = datetime.now() + timedelta(seconds=remaining)
                        message += " · " + tr("ui.progress.eta", remaining=_duration(remaining),
                                               end=end.strftime("%x %H:%M"))
            if self.cancel.is_set():
                message = tr("Pausando…") + " " + message
            self.metrics.set(message)
        self.poll_id = self.window.after(150, self.poll)

    def pause(self):
        self.cancel.set()
        self.pause_button.configure(state="disabled")

    def close(self):
        if self.running:
            self.pause()
        else:
            self.window.after_cancel(self.poll_id)
            self.window.destroy()

    def review(self):
        if self.result:
            self.open_result(self.result.translated_csv)
