"""Encoger una partición que ya existe, de forma segura: solo se mueve su FINAL.

Por qué así: mover el principio de una partición obliga a copiar todos sus datos a otro sitio
del disco; si algo falla a medias (un corte de luz, un sector malo) se pierde la partición
entera. Mover solo el final no copia nada: el sistema de ficheros se compacta hacia el
principio con su propia herramienta y luego se acorta la entrada de la tabla. Es lo que hacen
el Administrador de discos de Windows, el instalador de Ubuntu o Calamares.

Reglas:
  · Solo ntfs, ext4 y btrfs (de un solo disco). xfs no se puede encoger; lo cifrado (BitLocker,
    LUKS), LVM o RAID no se tocan.
  · El mínimo lo da la herramienta de cada sistema de ficheros, más un margen.
  · Se niega si la partición está montada, si Windows está hibernado o con «inicio rápido», o
    si el sistema de ficheros pide una revisión.
  · Al instalar: comprobar → encoger el sistema de ficheros → acortar la partición en la tabla
    (sfdisk -N: mismo inicio, tipo, UUID, nombre y atributos). Si un paso falla se para todo, y
    la tabla nunca queda más pequeña que el sistema de ficheros.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from typing import Callable

from .actions import Cmd
from .config import ShrinkPartition
from .hardware import GIB, MIB, Partition

RESIZABLE = ("ntfs", "ext4", "btrfs")
MOUNT_DIR = "/run/isoinstall-shrink"     # btrfs solo se encoge montado
MIN_FREED = 1 * GIB                      # menos no merece la pena

# Por qué no se puede, según lo que lsblk dice que hay dentro.
WHY_NOT = {
    "xfs": "xfs no se puede encoger (solo crecer).",
    "bitlocker": "Está cifrada con BitLocker: desactívalo en Windows o encógela desde Windows.",
    "crypto_luks": "Está cifrada (LUKS): no se toca desde aquí.",
    "lvm2_member": "Es parte de un LVM: no se toca desde aquí.",
    "linux_raid_member": "Es parte de un RAID: no se toca desde aquí.",
    "vfat": "Es FAT (como la EFI): no se encoge; si te sobra espacio, bórrala y créala de nuevo.",
    "swap": "Es swap: no tiene datos que conservar; bórrala y créala del tamaño que quieras.",
    "": "No se reconoce lo que tiene dentro: no se toca.",
}

# Textos para el instalador (diálogo y guía), en un solo sitio.
SAFE_CASE = (
    "Solo se encoge moviendo el FINAL de la partición: su principio y sus datos no se mueven de "
    "sitio. Es el caso seguro, el mismo que usan el Administrador de discos de Windows o el "
    "instalador de Ubuntu. Lo arriesgado es mover el principio (hay que copiar todos los datos y "
    "un fallo a medias pierde la partición entera), y eso no se hace nunca.\n"
    "Antes de tocar nada se comprueba el sistema de ficheros; si algo falla, la instalación se "
    "para sin seguir. Aun así, un corte de luz justo en ese momento puede dañarla: haz copia de "
    "lo importante.")
NTFS_NOTE = ("Windows hará una comprobación del disco (chkdsk) la primera vez que arranque: es "
             "normal. Si es la partición de Windows, déjale al menos 20–30 GiB libres para sus "
             "actualizaciones.")


@dataclass
class Probe:
    """Lo que se sabe de una partición para encogerla."""

    ok: bool
    filesystem: str = ""
    size: int = 0                # bytes, ahora
    minimum: int = 0             # bytes: lo mínimo al que se puede dejar (con margen)
    used: int = 0                # bytes: lo que dice la herramienta que hace falta (sin margen)
    why: str = ""                # si no se puede, por qué (para la persona)


Run = Callable[[list[str]], tuple[int, str]]


def _run(argv: list[str]) -> tuple[int, str]:
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=600,
                             env={"LC_ALL": "C", "PATH": "/usr/bin:/usr/sbin:/bin:/sbin"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)
    return out.returncode, (out.stdout or "") + (out.stderr or "")


def margin(fs: str, needed: int) -> int:
    """Lo que se deja de más sobre el mínimo, para que el sistema que ya había no se ahogue."""
    floor = 4 * GIB if fs == "ntfs" else 2 * GIB
    return max(floor, needed // 10)


def round_up_mib(n: int) -> int:
    return (n + MIB - 1) // MIB * MIB


def why_not(part: Partition) -> str:
    """Vacío si el tipo se puede encoger; si no, el motivo."""
    fs = (part.fstype or "").lower()
    if fs in RESIZABLE:
        return ""
    return WHY_NOT.get(fs, f"Tiene {part.fstype}: no se puede encoger desde aquí.")


def probe(part: Partition, sector_size: int, run: Run = _run) -> Probe:
    """Mira, sin escribir nada, hasta dónde se puede encoger. Tarda unos segundos con ntfs."""
    fs = (part.fstype or "").lower()
    size = part.size * sector_size
    if why := why_not(part):
        return Probe(False, fs, size, why=why)
    rc, out = run(["findmnt", "-rn", "-S", part.path, "-o", "TARGET"])
    if rc == 0 and out.strip():
        where = out.strip().splitlines()[0]
        return Probe(False, fs, size, why=f"Está montada en {where}: desmóntala (en Dolphin, "
                                           "«Desmontar») y vuelve a intentarlo.")
    try:
        needed = {"ntfs": _ntfs_needed, "ext4": _ext4_needed, "btrfs": _btrfs_needed}[fs](part.path, run)
    except ProbeError as exc:
        return Probe(False, fs, size, why=str(exc))
    minimum = round_up_mib(needed + margin(fs, needed))
    if minimum > size - MIN_FREED:
        return Probe(False, fs, size, minimum=minimum, used=needed,
                     why="Está casi llena: encogiéndola no quedaría al menos 1 GiB libre.")
    return Probe(True, fs, size, minimum=minimum, used=needed)


class ProbeError(Exception):
    pass


def _last_line(out: str) -> str:
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    return lines[-1] if lines else "sin detalles"


def ntfs_needed_from(rc: int, out: str) -> int:
    low = out.lower()
    if "hibernat" in low or "windows cache" in low or "unclean" in low or "fast restart" in low:
        raise ProbeError("Windows no se apagó del todo (hibernado o «inicio rápido»). Arranca "
                         "Windows, desactiva el inicio rápido (Opciones de energía) y apágalo "
                         "con Mayús pulsada mientras eliges «Apagar».")
    if "scheduled for check" in low or "chkdsk" in low:
        raise ProbeError("Windows tiene marcada esta partición para revisión. Arranca Windows, "
                         "deja que haga la comprobación (chkdsk) y apágalo del todo.")
    m = re.search(r"You might resize at (\d+) bytes", out)
    if rc != 0 or not m:
        raise ProbeError(f"ntfsresize no deja encogerla: {_last_line(out)}")
    return int(m.group(1))


def _ntfs_needed(path: str, run: Run) -> int:
    return ntfs_needed_from(*run(["ntfsresize", "--info", "--no-progress-bar", path]))


def ext4_needed_from(rc_dump: int, dump: str, rc_p: int, out_p: str) -> int:
    block = re.search(r"^Block size:\s+(\d+)", dump, re.M)
    blocks = re.search(r"Estimated minimum size of the filesystem:\s+(\d+)", out_p)
    if rc_dump != 0 or not block:
        raise ProbeError(f"No se puede leer el ext4: {_last_line(dump)}")
    if rc_p != 0 or not blocks:
        raise ProbeError(f"resize2fs no deja encogerla: {_last_line(out_p)}")
    return int(blocks.group(1)) * int(block.group(1))


def _ext4_needed(path: str, run: Run) -> int:
    rc_dump, dump = run(["dumpe2fs", "-h", path])
    rc_p, out_p = run(["resize2fs", "-P", path])
    return ext4_needed_from(rc_dump, dump, rc_p, out_p)


def btrfs_needed_from(rc: int, out: str) -> int:
    total = re.search(r"Total devices (\d+)", out)
    dev = re.search(r"devid\s+\d+\s+size\s+(\d+)\s+used\s+(\d+)", out)
    if rc != 0 or not total or not dev:
        raise ProbeError(f"No se puede leer el btrfs: {_last_line(out)}")
    if int(total.group(1)) != 1:
        raise ProbeError("Ese btrfs ocupa varios discos: no se toca desde aquí.")
    return int(dev.group(2))         # espacio ya repartido en bloques: no se baja de ahí


def _btrfs_needed(path: str, run: Run) -> int:
    return btrfs_needed_from(*run(["btrfs", "filesystem", "show", "--raw", path]))


# --- al instalar ---------------------------------------------------------------------------------


def shrink_cmds(s: ShrinkPartition, sector_size: int) -> list[Cmd]:
    """Comprobar, encoger el sistema de ficheros y acortar la partición, en ese orden."""
    sectors = s.end - s.start + 1
    size = sectors * sector_size
    cmds: list[Cmd] = []
    match s.filesystem:
        case "ntfs":
            # Primero en seco: si ntfsresize ve cualquier problema, no se ha escrito nada.
            cmds += [Cmd("ntfsresize", "--no-progress-bar", "--no-action", "--size", str(size), s.path),
                     Cmd("ntfsresize", "--no-progress-bar", "--size", str(size), s.path,
                         stdin="y\n", destructive=True)]
        case "ext4":
            cmds += [Cmd("e2fsck", "-f", "-p", s.path, ok_codes=(0, 1)),     # 1 = corrigió algo
                     Cmd("resize2fs", s.path, f"{size // 1024}K", destructive=True)]
        case "btrfs":
            cmds += [Cmd("btrfs", "check", "--readonly", s.path),
                     Cmd("mount", "--mkdir", s.path, MOUNT_DIR),
                     Cmd("btrfs", "filesystem", "resize", str(size), MOUNT_DIR, destructive=True),
                     Cmd("umount", MOUNT_DIR)]
        case _:
            raise ValueError(f"No se puede encoger {s.filesystem}")
    # sfdisk -N cambia solo esa partición; lo que no se le da (tipo, UUID, nombre, atributos)
    # se queda como estaba. Nunca borra firmas: el sistema de ficheros sigue ahí.
    cmds.append(Cmd("sfdisk", "--wipe-partitions", "never", "-N", str(s.number), s.device,
                    stdin=f"{s.start},{sectors}\n", destructive=True))
    return cmds
