"""La distro de la que sale la ISO («base»): Arch (lo de siempre) o Void.

Lo común (pantallas, disco, hardware, catálogo) no depende de la base. Lo que sí cambia, y las
pantallas tienen que saber, vive aquí: qué kernels y gestores de arranque se ofrecen, si hay
snapshots, cómo se reconoce el sistema live y cómo se pregunta si existe un paquete. El plan de
instalación de cada base está en plan.py (Arch) y plan_void.py (Void).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ARCH, VOID = "arch", "void"
BASES = (ARCH, VOID)

# Lo que se ofrece en la pantalla «Sistema»: (texto, valor).
KERNELS = {
    ARCH: [("linux (el estándar, recomendado)", "linux"),
           ("linux-lts (soporte largo, más conservador)", "linux-lts"),
           ("linux-zen (ajustado para escritorio y juegos)", "linux-zen")],
    VOID: [("linux (el estándar, recomendado)", "linux"),
           ("linux-lts (soporte largo, más conservador)", "linux-lts"),
           ("linux-mainline (lo último de kernel.org)", "linux-mainline")],
}
BOOTLOADERS = {
    ARCH: [("GRUB (recomendado: snapshots, dual boot, BIOS)", "grub"),
           ("systemd-boot (solo UEFI, sencillo y rápido)", "systemd-boot")],
    # Void no usa systemd: solo GRUB.
    VOID: [("GRUB (dual boot, UEFI y BIOS)", "grub")],
}
# Snapshots de btrfs con snapper (y arrancarlas desde GRUB): por ahora, solo en Arch.
SNAPSHOTS = {ARCH: True, VOID: False}

# Dónde monta cada ISO live su medio de arranque: archiso, y dracut (dmsquash-live) en Void.
LIVE_MOUNTS = {ARCH: Path("/run/archiso/bootmnt"), VOID: Path("/run/initramfs/live")}


def normalize(base: str | None) -> str:
    return base if base in BASES else ARCH


def kernels(base: str) -> list[tuple[str, str]]:
    return KERNELS[normalize(base)]


def bootloaders(base: str) -> list[tuple[str, str]]:
    return BOOTLOADERS[normalize(base)]


def has_snapshots(base: str) -> bool:
    return SNAPSHOTS[normalize(base)]


def running_live() -> bool:
    """¿Estamos en la ISO live? Solo ahí el instalador ejecuta de verdad."""
    return Path("/run/archiso").is_dir() or LIVE_MOUNTS[VOID].is_dir()


def live_medium_mount() -> Path | None:
    return next((p for p in LIVE_MOUNTS.values() if p.is_dir()), None)


def package_exists(base: str, name: str) -> bool:
    """¿Está en los repos? Sin el gestor de paquetes (probando fuera de la ISO): no se bloquea."""
    argv = ["xbps-query", "-R", name] if normalize(base) == VOID else ["pacman", "-Si", name]
    try:
        r = subprocess.run(argv, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return True
    return r.returncode == 0


def power_command(action: str) -> list[str]:
    """reboot / poweroff: con systemd (Arch) por systemctl; en Void (runit), las órdenes de siempre."""
    from shutil import which
    if which("systemctl") and Path("/run/systemd/system").is_dir():
        return ["systemctl", action]
    return [action]
