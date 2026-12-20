"""Language selection and offline strings for the LingoForge desktop UI."""
from __future__ import annotations

import ctypes
import csv
import json
import locale
import os
import tempfile
from functools import lru_cache
from pathlib import Path

LANGUAGES = {
    "en": "English", "zh": "简体中文", "hi": "हिन्दी", "es": "Español",
    "ar": "العربية", "fr": "Français", "bn": "বাংলা", "pt": "Português",
    "id": "Bahasa Indonesia", "ur": "اردو",
}
FOLLOW_WINDOWS = "system"
_language = "en"


@lru_cache(maxsize=1)
def _messages():
    with Path(__file__).with_name("interface_messages.csv").open(encoding="utf-8", newline="") as source:
        return {row.pop("message"): row for row in csv.DictReader(source, delimiter="¦")}


def tr(message, *, language=None, **values):
    labels = _messages().get(message, {})
    result = labels.get(language or _language) or labels.get("en") or message
    return result.format(**values) if values else result


def is_right_to_left():
    return _language in ("ar", "ur")


def windows_language():
    if os.name == "nt":
        try:
            language_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            # LANGID encodes a dialect in its upper bits; keep the primary language.
            return {9: "en", 4: "zh", 57: "hi", 10: "es", 1: "ar", 12: "fr",
                    69: "bn", 22: "pt", 33: "id", 32: "ur"}.get(language_id & 0x3ff, "en")
        except (AttributeError, OSError):
            pass
    name = (locale.getlocale()[0] or "").replace("_", "-").lower().split("-", 1)[0]
    return name if name in LANGUAGES else "en"


def activate_language(preference, detected=None):
    global _language
    if preference in LANGUAGES:
        _language = preference
    else:
        detected = windows_language() if detected is None else detected
        _language = detected if detected in LANGUAGES else "en"
    return _language


def preference_path():
    local = os.environ.get("LOCALAPPDATA")
    folder = Path(local) if local else Path.home() / ".local" / "share"
    return folder / "LingoForge" / "interface.json"


def load_preference():
    try:
        with preference_path().open(encoding="utf-8") as source:
            preference = json.load(source)
    except (OSError, ValueError):
        return None
    return preference if isinstance(preference, str) and (
        preference == FOLLOW_WINDOWS or preference in LANGUAGES
    ) else None


def save_preference(preference):
    if preference != FOLLOW_WINDOWS and preference not in LANGUAGES:
        raise ValueError("Unsupported interface language")
    path = preference_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as temporary:
        staged = Path(temporary) / path.name
        staged.write_text(json.dumps(preference), encoding="utf-8")
        os.replace(staged, path)


def choose_language(parent, preference, detected):
    import tkinter as tk
    from tkinter import ttk

    dialog = tk.Toplevel(parent)
    if parent.winfo_viewable():
        dialog.transient(parent)
    dialog.resizable(False, False)
    dialog.columnconfigure(0, weight=1)
    frame = ttk.Frame(dialog, padding=18)
    frame.grid(sticky="nsew")
    frame.columnconfigure(0, weight=1)
    current = preference or FOLLOW_WINDOWS
    options = (FOLLOW_WINDOWS, *LANGUAGES)
    selected = None
    heading = ttk.Label(frame, font=("Segoe UI", 12, "bold"))
    heading.grid(row=0, column=0, columnspan=2, sticky="w")
    menu = ttk.Combobox(frame, state="readonly", width=42)
    menu.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 14))
    accept = ttk.Button(frame)
    accept.grid(row=2, column=1, sticky="e")

    def preview(_event=None):
        choice = options[max(menu.current(), 0)] if _event else current
        language = detected if choice == FOLLOW_WINDOWS else choice
        title = tr("ui.language", language=language)
        dialog.title(f"LingoForge | {title}")
        heading.configure(text=title)
        accept.configure(text=tr("ui.continue", language=language))
        system = tr("ui.follow_windows", language=language, name=LANGUAGES[detected])
        menu.configure(values=(system, *LANGUAGES.values()))
        menu.current(options.index(choice))

    def submit(_event=None):
        nonlocal selected
        selected = options[menu.current()]
        dialog.destroy()

    accept.configure(command=submit)
    preview()
    menu.bind("<<ComboboxSelected>>", preview)
    dialog.bind("<Return>", submit)
    dialog.bind("<Escape>", lambda _: dialog.destroy())
    dialog.wait_visibility()
    dialog.grab_set()
    menu.focus_set()
    dialog.wait_window()
    return selected
