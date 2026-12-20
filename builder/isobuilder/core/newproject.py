"""Crear un proyecto nuevo con valores sensatos (los de este ordenador) a partir de un nombre."""

from __future__ import annotations

import shutil
from pathlib import Path

from isoinstall.backend.catalog import BUILTIN_FILE

from . import hostinfo
from .project import TEMPLATE, ProjectError, load_project, make_id
from .tomlwrite import save_project

DEFAULT_LOCALE = "es_ES.UTF-8"   # español de España
DEFAULT_TIMEZONE = "Europe/Madrid"
DEFAULT_COUNTRY = "Spain"         # servidores de descarga
DEFAULT_KEYMAP = "es"      # consola: español de España
DEFAULT_XKB = "es"         # escritorio: español de España


def default_folder(name: str) -> Path:
    """~/isobuilder/<id>: donde va cada distro si no se elige otra carpeta."""
    return Path.home() / "isobuilder" / make_id(name)


def create_project(dest: Path, name: str, host: hostinfo.HostLocale | None = None,
                   distro_id: str = "", base: str = "arch") -> Path:
    """Crea el proyecto en `dest` (vacía o inexistente) y devuelve la ruta de distro.toml."""
    dest = Path(dest).expanduser().resolve()
    if dest.exists() and any(dest.iterdir()):
        raise ProjectError(f"La carpeta {dest} ya tiene cosas dentro. Elige una vacía.")
    dest.mkdir(parents=True, exist_ok=True)
    toml = dest / "distro.toml"
    toml.write_text(TEMPLATE.format(file=toml.name, name=name.replace('"', ""), id=distro_id or make_id(name),
                                    base=base))
    shutil.copy2(BUILTIN_FILE, dest / "catalog.toml")
    (dest / ".gitignore").write_text("work/\nout/\n")
    if host is not None:
        p = load_project(toml)
        # Por defecto todo es de España (idioma, teclado, hora y servidores); de este ordenador
        # solo se copia lo que no contradiga eso. El botón «Usar los de este ordenador» copia el resto.
        p.live_keymap, p.live_xkb_layout = DEFAULT_KEYMAP, DEFAULT_XKB
        p.installer_defaults.update(locale=DEFAULT_LOCALE, keymap=DEFAULT_KEYMAP, xkb_layout=DEFAULT_XKB,
                                    timezone=DEFAULT_TIMEZONE, mirror_country=DEFAULT_COUNTRY)
        save_project(p)
    return toml
