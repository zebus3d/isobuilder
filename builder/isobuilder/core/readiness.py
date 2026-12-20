"""Comprobaciones previas, en lenguaje llano, para guiar a quien no ha hecho nunca una ISO.

Cada `Check` dice si está bien, qué significa y, si se puede arreglar desde la app, cómo (`fix`).
Sin Qt: la GUI solo las pinta.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from isoinstall.backend import sysdata

from .build import check_environment
from .project import Project

GIB = 1024 ** 3
SPACE_NEEDED_GIB = 20          # work/ de archiso + repo local + la ISO, con Plasma
OVMF = Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd")


@dataclass
class Check:
    key: str
    ok: bool
    title: str
    detail: str
    fix: str = ""              # acción que la GUI sabe hacer ("install:archiso"…), o "" si no hay


def _free_gib(path: Path) -> float:
    p = path
    while not p.exists():
        p = p.parent
    return shutil.disk_usage(p).free / GIB


def _tilde(path: Path) -> str:
    """La ruta como la escribe una persona: ~/… si está dentro de su carpeta personal."""
    home = Path.home()
    return f"~/{path.relative_to(home)}" if path.is_relative_to(home) and path != home else str(path)


def build_checks(project: Project, online: bool | None = None) -> list[Check]:
    checks = []
    missing = check_environment(project.base)
    if missing and project.is_void:
        checks.append(Check("tools", False, "Faltan herramientas para crear ISOs de Void",
                            "xbps y void-mklive se descargan solos al construir; solo hacen falta "
                            "estas, que trae casi cualquier Linux:\n" + "\n".join(missing)))
    elif project.is_void:
        checks.append(Check("tools", True, "Herramientas para crear ISOs de Void",
                            "git, curl y tar están; xbps y void-mklive se descargan solos al construir."))
    elif missing:
        checks.append(Check("tools", False, "Faltan las herramientas para crear ISOs",
                            "Hace falta el paquete «archiso» (el mismo que usa Arch para sus ISOs). "
                            "Se instala una vez y pide tu contraseña.\n" + "\n".join(missing),
                            "install:archiso"))
    else:
        checks.append(Check("tools", True, "Herramientas para crear ISOs instaladas",
                            "archiso, makepkg y repo-add están disponibles."))
    free = _free_gib(project.work_dir)
    ok = free >= SPACE_NEEDED_GIB
    checks.append(Check("space", ok, f"Espacio libre: {free:.0f} GB",
                        f"Hacen falta unos {SPACE_NEEDED_GIB} GB mientras se crea la ISO "
                        f"(en {_tilde(project.root)}). " + ("Suficiente." if ok else
                        "Libera espacio o mueve el proyecto a otro disco.")))
    if online is None:
        online = sysdata.online()
    checks.append(Check("net", online, "Conexión a Internet" if online else "Sin conexión a Internet",
                        ("Se descargan los paquetes de Void." if project.is_void else
                         "Se descargan los paquetes de Arch y los de AUR.") if online else
                        "Hace falta Internet para descargar los paquetes. Revisa la conexión."))
    return checks


def vm_checks() -> list[Check]:
    checks = []
    has_qemu = shutil.which("qemu-system-x86_64") is not None
    checks.append(Check("qemu", has_qemu, "Máquina virtual (QEMU)" + ("" if has_qemu else ": no instalada"),
                        "Sirve para arrancar la ISO en una ventana, sin tocar tu ordenador.",
                        "" if has_qemu else "install:qemu-desktop"))
    checks.append(Check("ovmf", OVMF.is_file(), "Arranque UEFI para la máquina virtual"
                        + ("" if OVMF.is_file() else ": no instalado"),
                        "Firmware moderno (OVMF), como el de los ordenadores actuales.",
                        "" if OVMF.is_file() else "install:edk2-ovmf"))
    return checks


def all_ok(checks: list[Check]) -> bool:
    return all(c.ok for c in checks)
