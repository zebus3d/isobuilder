"""Subvolúmenes de un btrfs que ya existe (solo lectura).

Muchas distros guardan la home en un subvolumen (@home, home…): montar la partición a secas
dejaría los archivos en /home/@home/…, así que hay que montar el subvolumen.
"""

from __future__ import annotations

import re
import tempfile

from .resize import Run, _run


def parse(out: str) -> list[str]:
    """La salida de `btrfs subvolume list`: solo los que pueden ser un punto de montaje (los de
    arriba del todo y los @/algo de openSUSE), no snapshots ni los que crea Docker."""
    names = []
    for line in out.splitlines():
        m = re.search(r"\bpath (.+)$", line)
        name = m.group(1).strip() if m else ""
        if re.fullmatch(r"(@/)?[\w.@+-]+", name):
            names.append(name)
    return names


def list_subvolumes(path: str, run: Run = _run) -> list[str]:
    """Vacío si no tiene, o si no se ha podido leer."""
    rc, out = run(["findmnt", "-rn", "-S", path, "-o", "TARGET"])
    if rc == 0 and out.strip():
        rc, out = run(["btrfs", "subvolume", "list", out.strip().splitlines()[0]])
        return parse(out) if rc == 0 else []
    with tempfile.TemporaryDirectory(prefix="isoinstall-subvol-") as tmp:
        rc, _ = run(["mount", "-t", "btrfs", "-o", "ro,subvolid=5", path, tmp])
        if rc != 0:
            return []
        try:
            rc, out = run(["btrfs", "subvolume", "list", tmp])
        finally:
            run(["umount", tmp])
    return parse(out) if rc == 0 else []


def pick(mountpoint: str, subvols: list[str]) -> str:
    """El subvolumen que corresponde a ese uso (@home, home o @/home para /home), o vacío."""
    name = mountpoint.strip("/")
    if not name:
        return ""
    return next((s for s in (f"@{name}", name, f"@/{name}") if s in subvols), "")
