"""El tema de la distro: un tema global de Plasma propio, hecho a partir de Brisa oscuro.

La sección [theme] del proyecto dice qué cambia: colores, iconos, punteros, decoración de ventanas y
bordes; lo demás es Brisa oscuro. Con ello se hace el paquete <id>-theme, que instala los
recursos en /usr/share y un tema global con el nombre de la distro. El instalador lo pone como tema
de serie para todos los usuarios (/etc/xdg/kdeglobals) y la sesión live también lo usa.
No es lo mismo que «Tu Plasma» (plasma.py), que copia toda tu configuración personal.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from .project import Project

BREEZE_DARK = "org.kde.breezedark.desktop"
# Lo que dibuja las decoraciones hechas con SVG.
AURORAE = "org.kde.kwin.aurorae.v2"

# Como el de Brisa oscuro: el panel de serie y el fondo de pantalla normal.
LAYOUT = """loadTemplate("org.kde.plasma.desktop.defaultPanel")

var desktopsArray = desktopsForActivity(currentActivity());
for (var j = 0; j < desktopsArray.length; j++) {
    desktopsArray[j].wallpaperPlugin = 'org.kde.image';
}
"""


def package_name(p: Project) -> str:
    return f"{p.id}-theme"


def theme_id(p: Project) -> str:
    """El identificador del tema global (el de Brisa oscuro si el proyecto no cambia nada)."""
    return f"{p.id}.desktop" if p.has_theme else BREEZE_DARK


def depends(p: Project) -> list[str]:
    return ["plasma-workspace"] + (["aurorae"] if p.theme_decoration else [])


def defaults(p: Project) -> str:
    """El fichero `defaults` del tema global: qué pone en cada ajuste de Plasma."""
    colors, cursors, decoration = p.theme_path("colors"), p.theme_path("cursors"), p.theme_path("decoration")
    icons = p.theme_path("icons")
    window = [("library", AURORAE), ("theme", f"__aurorae__svg__{decoration.name}")] if decoration else \
        [("library", "org.kde.breeze"), ("theme", "Breeze")]
    if p.theme_borders:
        window += [("BorderSize", p.theme_borders), ("BorderSizeAuto", "false")]
    groups = [
        ("kdeglobals", "KDE", [("widgetStyle", "Breeze")]),
        ("kdeglobals", "General", [("ColorScheme", colors.stem if colors else "BreezeDark")]),
        ("kdeglobals", "Icons", [("Theme", icons.name if icons else "breeze-dark")]),
        ("plasmarc", "Theme", [("name", "default")]),
        ("Wallpaper", "", [("Image", "Next")]),
        ("kcminputrc", "Mouse", [("cursorTheme", cursors.name if cursors else "breeze_cursors")]),
        ("kwinrc", "org.kde.kdecoration2", window),
        ("ksplashrc", "KSplash", [("Theme", "org.kde.breeze.desktop")]),
    ]
    return "\n".join(f"[{file}]" + (f"[{group}]" if group else "") + "\n"
                     + "".join(f"{k}={v}\n" for k, v in keys) for file, group, keys in groups)


# Temas de iconos que ya están en cualquier instalación (o que son de otro paquete).
SYSTEM_ICONS = {"hicolor", "breeze", "breeze-dark", "Adwaita", "AdwaitaLegacy", "gnome", "oxygen", "locolor"}


def icon_parents(icons: Path) -> list[Path]:
    """Los temas de los que hereda (Inherits) y que están en la carpeta de al lado: sin ellos, los
    iconos que no trae el tema saldrían de Brisa."""
    found: dict[str, Path] = {}
    pending = [icons]
    while pending:
        index = pending.pop(0) / "index.theme"
        text = index.read_text(encoding="utf-8", errors="replace") if index.is_file() else ""
        m = re.search(r"^Inherits\s*=\s*(.+)$", text, re.M)
        for name in (n.strip() for n in m.group(1).split(",")) if m else ():
            parent = icons.parent / name
            if name and name not in SYSTEM_ICONS and name != icons.name and name not in found \
                    and (parent / "index.theme").is_file():
                found[name] = parent
                pending.append(parent)
    return list(found.values())


def prepare_tree(p: Project, root: Path) -> Path:
    """Monta en `root` los ficheros del paquete, tal como quedarán en el sistema."""
    if root.exists():
        shutil.rmtree(root)
    share = root / "usr/share"
    icons = p.theme_path("icons")
    sources = [(p.theme_path("colors"), "color-schemes"), (icons, "icons"),
               *((parent, "icons") for parent in (icon_parents(icons) if icons else [])),
               (p.theme_path("cursors"), "icons"), (p.theme_path("decoration"), "aurorae/themes")]
    for src, dest in sources:
        if src is None:
            continue
        target = share / dest / src.name
        target.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            # Los iconos y los punteros son en buena parte enlaces entre sí: se conservan.
            shutil.copytree(src, target, symlinks=True, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(".git", "__pycache__"))
        else:
            shutil.copyfile(src, target)
    lnf = share / "plasma/look-and-feel" / theme_id(p)
    (lnf / "contents/layouts").mkdir(parents=True)
    (lnf / "metadata.json").write_text(json.dumps({
        "KPackageStructure": "Plasma/LookAndFeel",
        "KPlugin": {"Id": theme_id(p), "Name": p.name, "Category": "", "License": "GPL",
                    "Description": f"El aspecto de {p.name}, a partir de Brisa oscuro",
                    "Authors": [{"Name": p.publisher or p.name}]},
    }, indent=4, ensure_ascii=False) + "\n", encoding="utf-8")
    (lnf / "contents/defaults").write_text(defaults(p), encoding="utf-8")
    (lnf / "contents/layouts/org.kde.plasma.desktop-layout.js").write_text(LAYOUT, encoding="utf-8")
    return root
