"""Perfiles de escritorio: TOML con paquetes, gestor de sesión y servicios.

Se leen de dos sitios, y el segundo gana:
  1. los que trae el instalador: isoinstall/profiles/*.toml (Arch) o isoinstall/profiles/void/*.toml;
  2. los que añade cada ISO (/etc/isoinstall/profiles/*.toml), p. ej. "Mi Plasma".

Un perfil puede heredar de otro con `extends = "plasma"`: suma paquetes y servicios.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

BUILTIN_DIR = Path(__file__).resolve().parent.parent / "profiles"
ISO_DIR = Path("/etc/isoinstall/profiles")


@dataclass
class DesktopProfile:
    id: str
    name: str
    description: str = ""
    order: int = 50
    display_manager: str = ""
    packages: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    # Tema global de Plasma de serie para todos los usuarios (/etc/xdg/kdeglobals); "" = el suyo.
    look_and_feel: str = ""


def builtin_dir(base: str = "arch") -> Path:
    return BUILTIN_DIR / "void" if base == "void" else BUILTIN_DIR


def load_profiles(dirs: list[Path] | None = None, base: str = "arch") -> dict[str, DesktopProfile]:
    raw: dict[str, dict] = {}
    for d in dirs if dirs is not None else [builtin_dir(base), ISO_DIR]:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.toml")):
            with f.open("rb") as fh:
                raw[f.stem] = tomllib.load(fh)
    profiles: dict[str, DesktopProfile] = {}
    for pid in raw:
        profiles[pid] = _resolve(pid, raw, set())
    return dict(sorted(profiles.items(), key=lambda kv: (kv[1].order, kv[1].name)))


def _resolve(pid: str, raw: dict[str, dict], seen: set[str]) -> DesktopProfile:
    if pid in seen:
        raise ValueError(f"Herencia circular en el perfil {pid!r}")
    seen.add(pid)
    data = raw[pid]
    base = DesktopProfile(id=pid, name=pid)
    parent = data.get("extends")
    if parent:
        if parent not in raw:
            raise ValueError(f"El perfil {pid!r} hereda de {parent!r}, que no existe")
        p = _resolve(parent, raw, seen)
        base = DesktopProfile(id=pid, name=p.name, description=p.description, order=p.order,
                              display_manager=p.display_manager, packages=list(p.packages),
                              services=list(p.services), look_and_feel=p.look_and_feel)
    base.name = data.get("name", base.name)
    base.description = data.get("description", base.description)
    base.order = int(data.get("order", base.order))
    base.display_manager = data.get("display_manager", base.display_manager)
    base.look_and_feel = data.get("look_and_feel", base.look_and_feel)
    for pkg in data.get("packages", []):
        if pkg not in base.packages:
            base.packages.append(pkg)
    for pkg in data.get("remove_packages", []):
        if pkg in base.packages:
            base.packages.remove(pkg)
    for svc in data.get("services", []):
        if svc not in base.services:
            base.services.append(svc)
    return base
