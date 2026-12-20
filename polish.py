from pathlib import Path
p = Path("nephelym_catalog.py")
s = p.read_text("utf8").replace(
    '    "KeyBindings": "controls", "KeybindModifyTitle": "controls", "PressAKey": "controls",\n    "InputMethod": "controls", "KeyboardMouse": "controls",',
    '    "KeybindModifyTitle": "controls", "PressAKey": "controls",'
)
p.write_text(s,"utf8")
p = Path("text_sections.py")
s=p.read_text("utf8").replace(
    'key ?mappings?|"\n    r"hot',
    'key ?mappings?|action ?mappings?|axis ?mappings?|bindings?|"\n    r"hot'
)
s=s.replace('r"keyboard (?:and|mouse)|reset', 'r"keyboard (?:and )?mouse|reset')
p.write_text(s,"utf8")
p = Path("README.md")
s=p.read_text("utf8")
before="4. Pulsá **Traducir selección**. Podés cerrar el juego y usar **Abrir resultado**"
after="""4. Marcá **Controles y teclas** para incluir acciones, avisos de reasignación y
   nombres de teclas localizables. El mismo nombre aparece como filtro del editor
   cuando abrís el catálogo de otro juego.
5. Pulsá **Traducir selección**. Podés cerrar el juego y usar **Abrir resultado**"""
assert before in s
p.write_text(s.replace(before,after),"utf8")
