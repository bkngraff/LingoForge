"""Group localizable text by visible feature, regardless of catalog origin."""
import re


SECTIONS = (
    "menus", "settings", "controls", "customization", "greetings", "dialogue",
    "items", "descriptions", "world", "characters", "other",
)

_CONTROL_METADATA = re.compile(
    r"\b(?:input|controls?|key ?bind(?:ings?)?|key ?mappings?|action ?mappings?|axis ?mappings?|bindings?|"
    r"hot ?keys?|shortcuts?|rebind(?:s|ing)?|button ?mappings?|game ?pad|keyboard)\b"
)
_CONTROL_ACTION = re.compile(
    r"\b(?:move(?:ment)? (?:forward|backwards?|left|right|up|down)|"
    r"camera (?:turn|look|zoom)|press (?:a|any|another) key(?: to .+)?|"
    r"key bindings?|key mappings?|keyboard shortcuts?|mouse sensitivity|"
    r"(?:left|right|middle) mouse button|mouse wheel (?:up|down)|space bar|"
    r"keyboard (?:and )?mouse|reset (?:key )?(?:bindings|controls))\b"
)
_CONTROL_LABELS = {
    "jump", "crouch", "sprint", "dodge", "toggle ui", "toggle crouch", "toggle sprint",
    "keybinds", "unbound",
}

def _words(value):
    value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", value)
    return re.sub(r"[\W_]+", " ", value.casefold()).strip()


def section(row):
    path = "/" + row.get("archivo", "").replace("\\", "/").casefold().lstrip("/")
    location = row.get("ruta_json", "").casefold()
    if "/dialogue/" in path and "greeting" in path:
        return "greetings"
    if "/dialogue/" in path or "/native/dialogue." in path:
        return "dialogue"
    meta = " ".join(_words(row.get(field, "")) for field in ("archivo", "ruta_json", "namespace", "key"))
    if "/native/controls." in path or _CONTROL_METADATA.search(meta):
        return "controls"
    if "description" in path or "description" in location:
        return "descriptions"
    if any(part in path for part in ("/items/", "/stores/", "/native/items.")):
        return "items"
    if "/world/" in path or "/ranch/" in path or "/quest" in path:
        return "world"
    if "/characters/" in path or "/breeding/" in path:
        return "characters"
    source = _words(row.get("original", ""))
    if source in _CONTROL_LABELS or _CONTROL_ACTION.fullmatch(source):
        return "controls"
    if "/native/settings." in path:
        return "settings"
    if "/native/customization." in path:
        return "customization"
    if "/native/menus." in path or "/ui/" in path:
        return "menus"
    return "other"


def coverage(rows, needs_translation):
    groups = {name: {} for name in SECTIONS}
    for row in rows:
        key = (row.data["namespace"], row.data["key"], row.data["original"])
        group = groups[section(row.data)]
        group[key] = group.get(key, True) and not needs_translation(row.data)
    return tuple((name, sum(entries.values()), len(entries)) for name, entries in groups.items())
