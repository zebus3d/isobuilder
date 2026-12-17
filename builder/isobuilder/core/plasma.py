"""Capturar la configuración de Plasma del usuario para la distro.

Copia una lista blanca de ficheros (nunca cuentas, carteras ni claves), y los recursos a los
que apuntan con ruta absoluta (fondos de pantalla, imágenes de avatar…) se copian aparte y la
ruta se reescribe a /usr/share/<id>/home/…, porque /home/<usuario> no existirá en otro equipo.

Resultado (carpeta `plasma/` del proyecto, que el usuario puede revisar y versionar):
  plasma/skel/.config/…       → /etc/skel/.config/…   (lo heredan los usuarios nuevos)
  plasma/skel/.local/share/…  → /etc/skel/.local/share/…
  plasma/assets/home/…        → /usr/share/<id>/home/…
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_FILES = [
    "kdeglobals", "kwinrc", "kwinrulesrc", "plasmarc", "plasmashellrc",
    "plasma-org.kde.plasma.desktop-appletsrc", "kscreenlockerrc", "ksplashrc", "kcminputrc",
    "kglobalshortcutsrc", "khotkeysrc", "krunnerrc", "plasmanotifyrc", "powerdevilrc",
    "systemsettingsrc", "klaunchrc", "breezerc", "konsolerc", "yakuakerc", "dolphinrc", "katerc",
    "kateschemarc", "spectaclerc", "gwenviewrc", "okularpartrc", "ksmserverrc", "kded6rc",
    "baloofilerc", "kactivitymanagerdrc",
    "fontconfig/fonts.conf", "xsettingsd/xsettingsd.conf",
]
CONFIG_DIRS = ["kdedefaults", "Kvantum", "gtk-3.0", "gtk-4.0"]
SHARE_DIRS = ["plasma", "color-schemes", "aurorae", "icons", "wallpapers", "konsole", "fonts",
              "kwin", "kxmlgui5", "plasma-systemmonitor", "dolphin/view_properties"]
# Aunque estén en una carpeta de la lista: nunca.
NEVER = re.compile(r"(kwallet|token|password|secret|oauth|accounts|kdeconnect|akonadi|"
                   r"\.kdbx$|id_rsa|\.gnupg|cookies|history)", re.IGNORECASE)
MAX_ASSET = 100 * 1024 * 1024


@dataclass
class CaptureReport:
    files: list[str] = field(default_factory=list)
    assets: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)     # rutas a /home que no se pudieron copiar
    skipped: list[str] = field(default_factory=list)
    total_bytes: int = 0

    def summary(self) -> str:
        mb = self.total_bytes / 1024 / 1024
        text = f"{len(self.files)} ficheros de configuración, {len(self.assets)} recursos, {mb:.1f} MiB"
        if self.unresolved:
            text += f"\nRutas a tu carpeta personal sin resolver ({len(self.unresolved)}): " + \
                    ", ".join(sorted(set(self.unresolved))[:8])
        return text


def capture_plasma(home: Path, dest: Path, distro_id: str) -> CaptureReport:
    home = home.expanduser().resolve()
    report = CaptureReport()
    if dest.exists():
        shutil.rmtree(dest)
    skel, assets = dest / "skel", dest / "assets"
    home_re = re.compile(r"(file://)?" + re.escape(str(home)) + r"(/[^\s\"',;\]\)]*)?")

    def rewrite(text: str) -> str:
        def repl(m: re.Match) -> str:
            rel = (m.group(2) or "").lstrip("/")
            src = home / rel
            if rel and src.is_file() and src.stat().st_size <= MAX_ASSET and not NEVER.search(rel):
                target = assets / "home" / rel
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, target)
                    report.assets.append(rel)
                    report.total_bytes += src.stat().st_size
                return (m.group(1) or "") + f"/usr/share/{distro_id}/home/{rel}"
            report.unresolved.append("~/" + rel if rel else "~")
            return m.group(0)
        return home_re.sub(repl, text)

    def copy_file(src: Path, rel: str) -> None:
        if NEVER.search(rel) or src.is_symlink():
            report.skipped.append(rel)
            return
        target = skel / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        data = src.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            target.write_bytes(data)
        else:
            target.write_text(rewrite(text), encoding="utf-8")
        report.files.append(rel)
        report.total_bytes += len(data)

    def copy_tree(base: Path, rel_prefix: str) -> None:
        if not base.is_dir():
            return
        for f in sorted(base.rglob("*")):
            if f.is_file():
                copy_file(f, f"{rel_prefix}/{f.relative_to(base)}")

    cfg = home / ".config"
    for name in dict.fromkeys(CONFIG_FILES):
        if (cfg / name).is_file():
            copy_file(cfg / name, f".config/{name}")
    for d in CONFIG_DIRS:
        copy_tree(cfg / d, f".config/{d}")
    share = home / ".local/share"
    for d in SHARE_DIRS:
        copy_tree(share / d, f".local/share/{d}")
    return report
