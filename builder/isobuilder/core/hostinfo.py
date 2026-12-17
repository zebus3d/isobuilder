"""Idioma, teclado y zona horaria de ESTE ordenador, para proponerlos como valores de la distro.

Solo lee ficheros de /etc y /usr/share/zoneinfo; sin Qt y sin root.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from isoinstall.backend.sysdata import COUNTRIES


@dataclass
class HostLocale:
    locale: str = "es_ES.UTF-8"
    keymap: str = "es"
    xkb_layout: str = "es"
    timezone: str = "Europe/Madrid"
    mirror_country: str = ""        # "" = servidores de todo el mundo


def _kv(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return {}
    out = {}
    for line in lines:
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"')
    return out


def _tab(path: Path) -> list[list[str]]:
    try:
        return [ln.split("\t") for ln in path.read_text().splitlines() if ln and not ln.startswith("#")]
    except OSError:
        return []


def country_for_timezone(tz: str, zoneinfo: Path = Path("/usr/share/zoneinfo")) -> str:
    """Nombre del país (de la lista del instalador) que corresponde a la zona, o ""."""
    codes = [row[0] for row in _tab(zoneinfo / "zone.tab") if len(row) >= 3 and row[2] == tz]
    names = {row[0]: row[1] for row in _tab(zoneinfo / "iso3166.tab") if len(row) >= 2}
    for code in codes:
        if names.get(code) in COUNTRIES:
            return names[code]
    return ""


def detect(etc: Path = Path("/etc"), zoneinfo: Path = Path("/usr/share/zoneinfo")) -> HostLocale:
    h = HostLocale()
    loc = _kv(etc / "locale.conf").get("LANG")
    if loc:
        h.locale = loc
    vc = _kv(etc / "vconsole.conf")
    h.keymap = vc.get("KEYMAP", h.keymap)
    x11 = _kv(etc / "X11/xorg.conf.d/00-keyboard.conf")
    h.xkb_layout = (vc.get("XKBLAYOUT") or x11.get("XkbLayout") or h.keymap).split(",")[0]
    try:
        target = os.readlink(etc / "localtime")
        if "zoneinfo/" in target:
            h.timezone = target.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    h.mirror_country = country_for_timezone(h.timezone, zoneinfo)
    return h
