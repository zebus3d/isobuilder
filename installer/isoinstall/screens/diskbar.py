"""Dibujo de un disco en la terminal: una barra con cada partición a escala y su leyenda.

Se dibuja el disco «ahora» y «después» para que se vea, sin saber de particiones, qué se
conserva, qué se borra y dónde irá el sistema nuevo.
"""

from __future__ import annotations

from dataclasses import dataclass

from rich.table import Table
from rich.text import Text

from ..backend.hardware import GIB, Disk, Partition, human_size

FREE = "free"
NEW = "new"

# Colores sobrios, poco saturados, para que el único que destaque sea el del sistema nuevo.
STYLE = {"efi": "#b39b6b", "windows": "#6f93ad", "linux": "#7f9f6e", "swap": "#8f84a8",
         "other": "#8a8a8a", FREE: "#3c3c3c", NEW: "#7aa2f7"}   # NEW: el color del tema


@dataclass
class Segment:
    kind: str
    size: int         # bytes
    label: str


def kind_of(p: Partition) -> str:
    if p.is_esp:
        return "efi"
    fs = (p.fstype or "").lower()
    if fs in ("ntfs", "exfat") or "windows" in p.label.lower():
        return "windows"
    if fs == "swap":
        return "swap"
    if fs in ("ext4", "btrfs", "xfs", "f2fs", "ext3"):
        return "linux"
    return "other"


def describe(p: Partition, disk: Disk) -> str:
    names = {"efi": "Arranque (EFI)", "windows": "Windows", "linux": "Linux", "swap": "Swap",
             "other": "Otro"}
    kind = kind_of(p)
    name = p.label if p.label and kind not in ("efi",) else names[kind]
    if kind == "windows" and p.label and p.label.lower() != "windows":
        name = f"{p.label} (Windows)"
    return name


def current(disk: Disk) -> list[Segment]:
    """Particiones y huecos del disco tal como está."""
    ss = disk.sector_size
    segs: list[Segment] = []
    pos = 2048
    for p in sorted(disk.partitions, key=lambda p: p.start):
        if p.start - pos > 2048 * 64:                 # huecos de más de 64 MiB
            segs.append(Segment(FREE, (p.start - pos) * ss, "Libre"))
        segs.append(Segment(kind_of(p), p.size * ss, describe(p, disk)))
        pos = p.start + p.size
    tail = disk.size - pos * ss
    if tail > 64 * 2 ** 20:
        segs.append(Segment(FREE, tail, "Libre"))
    return segs or [Segment(FREE, disk.size, "Vacío")]


def after(disk: Disk, mode: str, distro: str, root_size_gib: int = 0) -> list[Segment]:
    """Cómo quedará el disco con el modo elegido."""
    if mode == "auto":
        return [Segment("efi", GIB, "Arranque (EFI)"), Segment(NEW, disk.size - GIB, distro)]
    if mode == "alongside":
        free = disk.largest_free_bytes
        use = min(free, root_size_gib * GIB) if root_size_gib else free
        segs, placed = [], False
        for s in current(disk):
            if s.kind == FREE and not placed and s.size >= free - 64 * 2 ** 20:
                segs.append(Segment(NEW, use, distro))
                if s.size - use > 64 * 2 ** 20:
                    segs.append(Segment(FREE, s.size - use, "Libre"))
                placed = True
            else:
                segs.append(s)
        return segs
    return current(disk)


def columns(sizes: list[int], width: int) -> list[int]:
    """Columnas de cada trozo a escala; cada uno mide al menos 1 para que se vea."""
    total = sum(sizes) or 1
    cols = [max(1, round(s / total * width)) for s in sizes]
    while sum(cols) > width and max(cols) > 1:     # ajustar el redondeo
        cols[cols.index(max(cols))] -= 1
    while sum(cols) < width:
        cols[cols.index(max(cols))] += 1
    return cols


def bar(segs: list[Segment], width: int, new_color: str = "") -> Text:
    """La barra a escala."""
    cols = columns([s.size for s in segs], width)
    out = Text()
    for s, n in zip(segs, cols):
        color = new_color if s.kind == NEW and new_color else STYLE[s.kind]
        out.append("█" * n, style=color)   # el libre, por su color; más bajo hacía un escalón
    return out


def legend(segs: list[Segment], new_color: str = "", width: int = 64) -> Text:
    """«■ nombre tamaño» de cada trozo. Se parte en líneas solo ENTRE trozos (al ancho de la
    barra): si lo partiera la terminal, el tamaño podía quedar solo en la línea siguiente."""
    out = Text()
    used = 0
    for s in segs:
        item = Text()
        item.append("■ ", style=new_color if s.kind == NEW and new_color else STYLE[s.kind])
        item.append(s.label, style="bold" if s.kind == NEW else "")
        item.append(f" {human_size(s.size)}", style="dim")
        if used and used + 3 + item.cell_len > width:
            out.append("\n")
            used = 0
        elif used:
            out.append("   ")
            used += 3
        out.append_text(item)
        used += item.cell_len
    return out


def picture(disk: Disk, mode: str, distro: str, root_size_gib: int = 0, width: int = 64,
            new_color: str = "") -> Table:
    """«Ahora» y «Después», con su leyenda, listo para un Static."""
    t = Table.grid(padding=(0, 2))
    t.add_column(style="bold", no_wrap=True, justify="right")
    t.add_column()
    now = current(disk)
    t.add_row("Ahora", bar(now, width))
    t.add_row("", legend(now, width=width))
    if mode != "manual":
        later = after(disk, mode, distro, root_size_gib)
        t.add_row("", "")
        t.add_row("Después", bar(later, width, new_color))
        t.add_row("", legend(later, new_color, width=width))
    return t
