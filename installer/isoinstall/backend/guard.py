"""Comprobaciones de seguridad del disco, en el momento de instalar (acción `Guard`).

El plan se calcula con lo que se leyó de los discos al abrir el paso «Disco». Entre eso y
pulsar «Instalar» pueden pasar cosas: en el live con escritorio hay GParted, se puede enchufar o
quitar un USB (y entonces /dev/sdb puede ser otro disco) o montar algo en Dolphin. Antes de
escribir nada se comprueba que todo sigue como se leyó; si no, la instalación se para sin haber
tocado nada y se explica por qué.

Tres momentos:
  · same-disks: antes de todo. Cada disco que se va a tocar es el mismo (tamaño y modelo) y su
    tabla de particiones no ha cambiado (tipo, y cada partición en el mismo sitio y con su UUID).
  · not-busy: tras desmontar. Nada de lo que se va a borrar, formatear o encoger sigue montado,
    como swap activa o con algo abierto encima (LVM, LUKS, RAID): el kernel no soltaría esas
    particiones y un mkfs acabaría en la partición vieja.
  · kernel-sees: tras cambiar la tabla y antes de formatear. El kernel ve cada partición nueva
    exactamente donde la tabla dice; si no (no pudo releer la tabla), formatear sería escribir
    en otro sitio.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

from .hardware import Disk, detect_disks


class GuardFailed(Exception):
    """Algo no está como se esperaba: no se sigue."""


# --- lo que se guarda en el plan (JSON, para que el plan siga siendo solo datos) -----------------


def snapshot(disks: list[Disk]) -> str:
    """Lo que se leyó de esos discos: identidad y tabla."""
    return json.dumps([{
        "path": d.path, "size": d.size, "model": d.model, "table": d.table,
        "parts": sorted([p.number, p.start, p.size, p.partuuid.lower()] for p in d.partitions),
    } for d in disks])


def _describe(d: dict) -> str:
    return f"{d['path']}" + (f" ({d['model']})" if d.get("model") else "")


def check_same_disks(payload: str, read: Callable[[], list[Disk]] = detect_disks) -> list[str]:
    """Devuelve lo que ha cambiado (vacío si nada)."""
    now = {d.path: d for d in read()}
    problems = []
    for want in json.loads(payload):
        got = now.get(want["path"])
        if got is None:
            problems.append(f"{_describe(want)} ya no está.")
            continue
        if got.size != want["size"] or (got.model or "") != (want["model"] or ""):
            problems.append(f"{want['path']} ahora es otro disco ({got.describe()}): ¿se ha "
                            "enchufado o quitado algún disco?")
            continue
        parts = sorted([p.number, p.start, p.size, p.partuuid.lower()] for p in got.partitions)
        if got.table != want["table"] or parts != want["parts"]:
            problems.append(f"Las particiones de {_describe(want)} han cambiado desde que el "
                            "instalador las leyó (¿GParted u otro programa?).")
    return problems


# --- not-busy ----------------------------------------------------------------------------------

SYS_BLOCK = Path("/sys/class/block")
PROC_SWAPS = Path("/proc/swaps")
PROC_MOUNTS = Path("/proc/self/mountinfo")


def _mounted_sources() -> set[str]:
    """Dispositivos montados (por su ruta real), según el kernel."""
    out = set()
    try:
        for line in PROC_MOUNTS.read_text().splitlines():
            src = line.split(" - ", 1)[1].split()[1] if " - " in line else ""
            if src.startswith("/dev/"):
                out.add(str(Path(src).resolve()))
    except OSError:
        pass
    return out


def _swaps() -> set[str]:
    try:
        return {str(Path(ln.split()[0]).resolve())
                for ln in PROC_SWAPS.read_text().splitlines()[1:] if ln.strip()}
    except OSError:
        return set()


def _holders(dev: str) -> list[str]:
    try:
        return sorted(h.name for h in (SYS_BLOCK / Path(dev).name / "holders").iterdir())
    except OSError:
        return []


def _children(disk: str) -> list[str]:
    """Las particiones que el kernel ve ahora en ese disco."""
    name = Path(disk).name
    try:
        return sorted(f"/dev/{c.name}" for c in (SYS_BLOCK / name).iterdir()
                      if c.name.startswith(name) and (c / "partition").is_file())
    except OSError:
        return []


def check_not_busy(payload: str) -> list[str]:
    """payload: {"disks": [discos enteros que se vacían], "parts": [particiones que se tocan]}."""
    want = json.loads(payload)
    devs = list(want.get("parts", []))
    for disk in want.get("disks", []):
        devs += [disk] + _children(disk)
    mounted, swaps = _mounted_sources(), _swaps()
    problems = []
    for dev in dict.fromkeys(devs):
        real = str(Path(dev).resolve())
        if real in mounted:
            problems.append(f"{dev} sigue montada y no se ha podido desmontar.")
        elif real in swaps:
            problems.append(f"{dev} se está usando como swap y no se ha podido apagar.")
        elif held := _holders(dev):
            problems.append(f"{dev} está en uso por {', '.join(held)} (LVM, cifrado o RAID "
                            "abierto): ciérralo antes de instalar.")
    return problems


# --- kernel-sees -------------------------------------------------------------------------------


def _sysfs_geometry(dev: str) -> tuple[int, int] | None:
    """(inicio, tamaño) en bytes según el kernel. sysfs cuenta siempre en sectores de 512."""
    base = SYS_BLOCK / Path(dev).name
    try:
        return int((base / "start").read_text()) * 512, int((base / "size").read_text()) * 512
    except (OSError, ValueError):
        return None


def _table(disk: str) -> dict[int, tuple[int, int]]:
    """La tabla escrita en el disco ahora mismo: número → (inicio, tamaño) en bytes."""
    import subprocess
    try:
        out = subprocess.run(["sfdisk", "-J", disk], capture_output=True, text=True, timeout=20).stdout
        pt = json.loads(out)["partitiontable"]
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError):
        return {}
    ss = int(pt.get("sectorsize", 512))
    parts = {}
    for p in pt.get("partitions", []):
        num = int("".join(ch for ch in p["node"][len(disk):] if ch.isdigit()) or 0)
        parts[num] = (int(p["start"]) * ss, int(p["size"]) * ss)
    return parts


def check_kernel_sees(payload: str, tries: int = 10, wait: float = 0.5,
                      table: Callable[[str], dict[int, tuple[int, int]]] = _table,
                      geometry: Callable[[str], tuple[int, int] | None] = _sysfs_geometry) -> list[str]:
    """payload: {disco: [[número, ruta], ...]}: las particiones que se van a formatear o montar.
    Cada una tiene que estar en la tabla escrita y el kernel tiene que verla en el mismo sitio.
    Se reintenta unos segundos: udev tarda un poco en crear los /dev nuevos."""
    want = json.loads(payload)
    problems: list[str] = []
    for attempt in range(tries):
        problems = []
        for disk, parts in want.items():
            written = table(disk)
            for number, dev in parts:
                if number not in written:
                    problems.append(f"{dev} no está en la tabla de particiones de {disk}.")
                    continue
                got = geometry(dev)
                if got is None:
                    problems.append(f"El kernel no ve {dev}.")
                elif got != written[number]:
                    problems.append(f"El kernel ve {dev} en otro sitio que la tabla nueva (no ha "
                                    "podido releerla: algo del disco sigue en uso).")
        if not problems or attempt == tries - 1:
            break
        time.sleep(wait)
    return problems


CHECKS = {"same-disks": check_same_disks, "not-busy": check_not_busy,
          "kernel-sees": check_kernel_sees}

HINTS = {
    "same-disks": "No se ha tocado ningún disco. Vuelve al paso «Disco» (se vuelven a leer) y "
                  "revisa lo elegido antes de instalar.",
    "not-busy": "Todavía no se ha borrado ni formateado nada. Desmóntalo o ciérralo (o reinicia "
                "el live) y vuelve a empezar la instalación.",
    "kernel-sees": "La tabla de particiones ya se ha cambiado, pero no se ha formateado nada. "
                   "Reinicia el live y vuelve a instalar: al arrancar, el kernel lee la tabla nueva.",
}


def run(kind: str, payload: str) -> None:
    problems = CHECKS[kind](payload)
    if problems:
        raise GuardFailed("\n".join(problems + [HINTS[kind]]))
