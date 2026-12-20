"""Unreal FText entries compiled into the Steam 0.761.13 build."""
import hashlib
import re
import struct

from csv_translation import read_csv_rows, write_csv_atomic

BUILD = "8321f7108c45164dbf24cd2ca9ba2b25715de86339adf3bfef61e9b7f9932597"
TEXT_FACTORY = 0x10B9900
AREAS = {
    "settings": ((0xFAA39F, 0xFB8000), (0x1025CC5, 0x1025CC6)),
    "customization": ((0xED8000, 0xED8ACF), (0xEE6900, 0xEE7100), (0xFC34EF, 0xFF1AB7)),
    "items": ((0x102A363, 0x102A364),),
}
KEY_AREAS = {
    "ResetDefaults": "settings", "SavePreset": "customization",
    "KeybindModifyTitle": "controls", "PressAKey": "controls",
    "Settings": "menus", "NewGame": "menus", "LoadGame": "menus", "ExitGame": "menus",
    "VariantEditor": "menus", "Gallery": "menus", "SkipDialogueTooltip": "dialogue",
    "TooltipInventory": "items", "TooltipBuy": "items", "TooltipSell": "items",
    "TradePopupBuy": "items", "TradePopupSell": "items",
}
# The table of actions and the shared Unreal InputCore display names are separate
# from the settings widget. The byte ranges only apply to BUILD.
CONTROL_ACTIONS = (0xF86004, 0xF88889)
CONTROL_LABELS = {0xF110FF: "Cancel", 0xF89834: "None"}
FIXED_KEY_NAME = re.compile(r"[A-Z0-9]|F(?:[1-9]|1[0-9]|2[0-4])|(?:L|R)[123]")
ARGUMENT = re.compile(rb"(\x4c\x8d[\x05\x0d]|\x48\x8d\x15)(.{4})", re.S)
CALL = re.compile(rb"\xe8(?=.{4})", re.S)


def native_rows(root, cancelled=lambda: False):
    exe = root / "OBF/Binaries/Win64/OBF-Win64-Shipping.exe"
    if not exe.is_file():
        return []
    image = exe.read_bytes()
    if hashlib.sha256(image).hexdigest() != BUILD:
        return []

    pe, = struct.unpack_from("<I", image, 0x3C)
    section_count, = struct.unpack_from("<H", image, pe + 6)
    header_size, = struct.unpack_from("<H", image, pe + 20)
    table = pe + 24 + header_size
    sections = {}
    for offset in range(table, table + 40 * section_count, 40):
        name = image[offset:offset + 8].rstrip(b"\0")
        sections[name] = struct.unpack_from("<III", image, offset + 12)
    code_rva, code_size, code = sections[b".text"]
    strings_rva, strings_size, strings = sections[b".rdata"]
    strings_end = strings + strings_size

    def literal(match):
        relative, = struct.unpack("<i", match[2])
        address = match.end() + code_rva - code + relative - strings_rva + strings
        if not strings <= address < strings_end:
            return ""
        end = address
        while end + 2 <= min(address + 4096, strings_end) and image[end:end + 2] != b"\0\0":
            end += 2
        return image[address:end].decode("utf-16le", errors="replace")

    rows = {}
    ambiguous = set()
    for call in CALL.finditer(image, code, code + code_size):
        offset = call.start()
        relative, = struct.unpack_from("<i", image, offset + 1)
        if offset + 5 + relative != TEXT_FACTORY:
            continue
        if cancelled():
            return []
        args = {arg[1]: arg for arg in ARGUMENT.finditer(image, offset - 138, offset)}
        ns = args.get(b"\x4c\x8d\x05")
        keyarg = args.get(b"\x4c\x8d\x0d")
        sourcearg = args.get(b"\x48\x8d\x15")
        if not (ns and keyarg and sourcearg):
            continue
        namespace = literal(ns)
        key = literal(keyarg)
        if namespace == "InputKeys":
            area = "controls"
        elif namespace == "OBF":
            area = KEY_AREAS.get(key)
            if CONTROL_ACTIONS[0] <= offset < CONTROL_ACTIONS[1] or CONTROL_LABELS.get(offset) == key:
                area = "controls"
            if area is None:
                area = next((name for name, ranges in AREAS.items()
                             if any(begin <= offset < end for begin, end in ranges)), None)
        else:
            continue
        if not area or not re.fullmatch(r"[\w.-]+", key):
            continue
        source = literal(sourcearg)
        if not any(c.isalpha() for c in source) or "\ufffd" in source:
            continue
        if namespace == "InputKeys" and FIXED_KEY_NAME.fullmatch(source):
            continue
        identity = namespace, key
        if identity in rows and rows[identity]["original"] != source:
            ambiguous.add(identity)
        elif identity not in rows:
            rows[identity] = dict(archivo=f"OBF/Content/Native/{area}.json", ruta_json=f"$.{key}",
                                  namespace=namespace, key=key, original=source,
                                  localized_actual="", traduccion="")
    return [row for identity, row in rows.items() if identity not in ambiguous]


def expanded_catalog(root, source, cancelled=lambda: False):
    extra = native_rows(root, cancelled)
    if not extra:
        return source
    original = [row.data for row in read_csv_rows(source)]
    existing = {(row["namespace"], row["key"]) for row in original}
    expanded = source.with_name("juego_ampliado.csv")
    rows = original + [row for row in extra if (row["namespace"], row["key"]) not in existing]
    # The installer can read a complete catalog while another process refreshes it.
    write_csv_atomic(expanded, rows)
    return expanded
