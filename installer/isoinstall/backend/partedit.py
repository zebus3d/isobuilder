"""Editor de particiones: el modelo, sin interfaz.

Los cambios (encoger, vaciar un disco, borrar, crear y asignar particiones) se apuntan en el `DiskConfig`
y no se ejecuta nada hasta la instalación. Aquí está todo lo que la interfaz necesita para
dibujar el disco «como quedará» y para cambiarlo, y lo que el plan necesita para ejecutarlo.

Solo se crean y borran particiones en discos GPT (o vacíos, o que se van a vaciar): en un disco
MBR se pueden usar las particiones que ya tiene, tal cual.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from .config import DiskConfig, NewPartition, PartitionAssignment, ShrinkPartition
from .labels import normalize
from .hardware import BIOS_BOOT_GUID, ESP_GUID, MIB, Disk, Partition, partition_path

ALIGN = 2048                    # 1 MiB en sectores de 512
MIN_FREE = 16 * MIB             # huecos más pequeños no se enseñan (son alineación)

# Para qué se puede usar una partición: (valor, texto para la gente)
PURPOSES = [("/", "Sistema (/)"), ("/home", "Tus archivos (/home)"), ("/efi", "Arranque EFI (/efi)"),
            ("swap", "Swap"), ("/boot", "/boot"), ("/var", "/var"), ("biosboot", "Arranque BIOS (1 MiB)")]
PURPOSE_NAMES = dict(PURPOSES)
FS_FOR = {"/efi": "vfat", "swap": "swap", "biosboot": ""}
FILESYSTEMS = ("btrfs", "ext4", "xfs")
BOOT_FILESYSTEMS = ("vfat", "ext4")

# Código de tipo GPT (sgdisk) según el uso.
TYPE_CODE = {"/": "8304", "/home": "8302", "/efi": "ef00", "swap": "8200", "biosboot": "ef02"}


@dataclass
class Region:
    """Una fila del editor: partición que ya existe, partición nueva o hueco libre."""

    kind: str                   # "part", "new" o "free"
    device: str
    start: int                  # sectores
    end: int                    # sectores, incluido
    sector_size: int = 512
    path: str = ""
    number: int = 0
    part: Partition | None = None
    assignment: PartitionAssignment | None = None
    shrink: ShrinkPartition | None = None      # si se va a encoger (end ya es el nuevo final)

    @property
    def size(self) -> int:
        return (self.end - self.start + 1) * self.sector_size

    @property
    def key(self) -> str:
        return self.path or f"free:{self.device}:{self.start}"


def disk_bounds(disk: Disk) -> tuple[int, int]:
    """Primer y último sector usables (GPT deja 34 sectores al final)."""
    return ALIGN, disk.size // disk.sector_size - 34


def editable(disk: Disk, d: DiskConfig) -> bool:
    """¿Se pueden crear y borrar particiones? Solo en GPT, en vacío o si se va a vaciar."""
    return disk.path in d.wipe or disk.table in ("gpt", "") or not disk.partitions


def kept_partitions(disk: Disk, d: DiskConfig) -> list[Partition]:
    if disk.path in d.wipe:
        return []
    return [p for p in disk.partitions if p.path not in d.delete]


def regions(disk: Disk, d: DiskConfig) -> list[Region]:
    """El disco como quedará, en orden: particiones (viejas y nuevas) y huecos libres."""
    ss = disk.sector_size
    assigned = {a.path: a for a in d.partitions}
    shrunk = {s.path: s for s in d.shrink}
    items: list[Region] = []
    for p in kept_partitions(disk, d):
        s = shrunk.get(p.path)
        items.append(Region("part", disk.path, p.start, s.end if s else p.start + p.size - 1, ss,
                            p.path, p.number, p, assigned.get(p.path), s))
    for n in d.create:
        if n.device == disk.path:
            items.append(Region("new", disk.path, n.start, n.end, ss, n.path, n.number, None,
                                assigned.get(n.path)))
    items.sort(key=lambda r: r.start)
    first, last = disk_bounds(disk)
    out: list[Region] = []
    cursor = first
    for r in items:
        _gap(out, disk, cursor, r.start - 1)
        out.append(r)
        cursor = max(cursor, r.end + 1)
    _gap(out, disk, cursor, last)
    return out


def _gap(out: list[Region], disk: Disk, start: int, end: int) -> None:
    start = (start + ALIGN - 1) // ALIGN * ALIGN
    if end >= start and (end - start + 1) * disk.sector_size >= MIN_FREE:
        out.append(Region("free", disk.path, start, end, disk.sector_size))


# --- qué proponer para una partición que ya existe --------------------------------------------


def filesystems_for(mountpoint: str) -> tuple[str, ...]:
    """Los sistemas de ficheros que se pueden elegir para ese uso (vacío = no se elige)."""
    if not mountpoint or mountpoint in FS_FOR:
        return ()
    return BOOT_FILESYSTEMS if mountpoint == "/boot" else FILESYSTEMS


def must_format(part: Partition, mountpoint: str, filesystem: str) -> bool:
    """¿Hay que formatearla sí o sí? Solo si tiene otro sistema de ficheros que el elegido."""
    if not mountpoint or mountpoint == "biosboot":
        return False
    return FS_FOR.get(mountpoint, filesystem) != (part.fstype or "").lower()


def propose(part: Partition, mountpoint: str, default_fs: str) -> tuple[str, bool]:
    """(sistema de ficheros, formatear) de partida. El sistema (/) y un /boot de Linux se
    formatean (quedan restos de la distro anterior); lo demás se conserva siempre que se pueda."""
    current = (part.fstype or "").lower()
    options = filesystems_for(mountpoint)
    if not options:
        fs = FS_FOR.get(mountpoint, "")
    elif mountpoint == "/":
        fs = default_fs
    else:
        fs = current if current in options else (default_fs if default_fs in options else options[0])
    fmt = mountpoint == "/" or (mountpoint == "/boot" and fs != "vfat")
    return fs, fmt or must_format(part, mountpoint, fs)


# --- cambios ---------------------------------------------------------------------------------


def wipe(disk: Disk, d: DiskConfig) -> None:
    """Tabla GPT nueva: el disco queda vacío (se borra todo lo que tenga)."""
    paths = {p.path for p in disk.partitions} | {n.path for n in d.create if n.device == disk.path}
    d.partitions = [a for a in d.partitions if a.path not in paths]
    d.create = [n for n in d.create if n.device != disk.path]
    d.delete = [p for p in d.delete if p not in paths]
    d.shrink = [s for s in d.shrink if s.device != disk.path]
    if disk.path not in d.wipe:
        d.wipe.append(disk.path)


def reset(disk: Disk, d: DiskConfig) -> None:
    """Deshace todo lo apuntado en ese disco."""
    paths = {p.path for p in disk.partitions} | {n.path for n in d.create if n.device == disk.path}
    d.partitions = [a for a in d.partitions if a.path not in paths]
    d.create = [n for n in d.create if n.device != disk.path]
    d.delete = [p for p in d.delete if p not in paths]
    d.wipe = [w for w in d.wipe if w != disk.path]
    d.shrink = [s for s in d.shrink if s.device != disk.path]


def remove(region: Region, d: DiskConfig) -> None:
    """Borra una partición (si es nueva, simplemente deja de crearse)."""
    d.partitions = [a for a in d.partitions if a.path != region.path]
    d.shrink = [s for s in d.shrink if s.path != region.path]
    if region.kind == "new":
        d.create = [n for n in d.create if n.path != region.path]
    elif region.kind == "part" and region.path not in d.delete:
        d.delete.append(region.path)


def _next_number(disk: Disk, d: DiskConfig) -> int:
    used = {p.number for p in kept_partitions(disk, d)} | \
           {n.number for n in d.create if n.device == disk.path}
    n = 1
    while n in used:
        n += 1
    return n


def create(disk: Disk, free: Region, size_bytes: int, mountpoint: str, filesystem: str,
           d: DiskConfig, label: str = "") -> NewPartition:
    """Crea una partición al principio del hueco `free`; 0 o más que el hueco = todo el hueco."""
    ss = disk.sector_size
    sectors = size_bytes // ss if size_bytes else 0
    if not sectors or free.start + sectors - 1 > free.end:
        end = free.end
    else:
        end = (free.start + sectors) // ALIGN * ALIGN - 1   # termina justo antes de un MiB
        end = max(end, free.start + ALIGN - 1)
    num = _next_number(disk, d)
    new = NewPartition(disk.path, num, free.start, end, partition_path(disk.path, num),
                       str(uuid.uuid4()), TYPE_CODE.get(mountpoint, "8300"))
    d.create.append(new)
    assign(new.path, mountpoint, filesystem, True, d, label)
    return new


def shrink_max_end(disk: Disk, region: Region, d: DiskConfig) -> int:
    """Hasta dónde puede llegar el final al encoger: el de ahora, o justo antes de la siguiente
    partición (por si ya se creó una nueva en el hueco que dejó un encogido anterior)."""
    p = region.part
    end = p.start + p.size - 1
    starts = [q.start for q in kept_partitions(disk, d) if q.start > p.start] + \
             [n.start for n in d.create if n.device == disk.path and n.start > p.start]
    return min([end] + [s - 1 for s in starts])


def shrink(disk: Disk, region: Region, new_bytes: int, filesystem: str,
           d: DiskConfig) -> ShrinkPartition | None:
    """Apunta encoger la partición a `new_bytes` (solo se mueve su final). Si queda del tamaño de
    ahora, se olvida el encogido. Devuelve lo apuntado, o None si no se encoge."""
    p = region.part
    if region.kind != "part" or p is None:
        raise ValueError("Solo se encogen particiones que ya existen.")
    d.shrink = [s for s in d.shrink if s.path != p.path]
    old_end = p.start + p.size - 1
    end = p.start + new_bytes // disk.sector_size - 1
    if end >= old_end:
        return None
    if end > shrink_max_end(disk, region, d):
        raise ValueError("Se solaparía con la partición nueva que va detrás: quítala antes.")
    s = ShrinkPartition(disk.path, p.number, p.path, (p.fstype or "").lower(), p.start, end, old_end)
    s.filesystem = filesystem or s.filesystem
    d.shrink.append(s)
    return s


def assign(path: str, mountpoint: str, filesystem: str, fmt: bool, d: DiskConfig,
           label: str = "", subvol: str = "") -> None:
    """Qué hacer con una partición; mountpoint vacío = no usarla."""
    d.partitions = [a for a in d.partitions if a.path != path]
    for n in d.create:                       # en una nueva, el tipo sigue al uso
        if n.path == path:
            n.type_code = TYPE_CODE.get(mountpoint, "8300")
            fmt = True
    if mountpoint:
        fs = FS_FOR.get(mountpoint, filesystem)
        fs = fs or filesystem
        keep_subvol = subvol if fs == "btrfs" and not fmt else ""
        d.partitions.append(PartitionAssignment(path, mountpoint, fmt, fs, normalize(fs, label),
                                                keep_subvol))


def suggest(disk: Disk, d: DiskConfig, uefi: bool, root_fs: str, all_disks: list[Disk]) -> str:
    """Rellena el hueco libre más grande con lo necesario para instalar. Devuelve qué hizo, o
    un texto de error que empieza por «!»."""
    frees = [r for r in regions(disk, d) if r.kind == "free"]
    if not editable(disk, d):
        return "!Este disco usa MBR: vacíalo (tabla nueva) para poder crear particiones."
    if not frees:
        return "!No queda espacio libre en este disco: borra alguna partición o vacíalo."
    free = max(frees, key=lambda r: r.size)
    done = []
    if uefi and not any(a.mountpoint in ("/efi", "/boot") for a in d.partitions):
        esp = next((p for dk in all_disks for p in kept_partitions(dk, d) if p.is_esp), None)
        if esp is not None:
            assign(esp.path, "/efi", "vfat", False, d)
            done.append(f"usa la EFI que ya hay ({esp.path})")
        else:
            new = create(disk, free, 1024 * MIB, "/efi", "vfat", d)
            done.append(f"crea la EFI ({new.path}, 1 GiB)")
            free = max((r for r in regions(disk, d) if r.kind == "free"), key=lambda r: r.size)
    if not uefi and needs_bios_boot(disk, d) and not has_bios_boot(disk, d):
        new = create(disk, free, MIB, "biosboot", "", d)
        done.append(f"crea la de arranque BIOS ({new.path})")
        free = max((r for r in regions(disk, d) if r.kind == "free"), key=lambda r: r.size)
    if not any(a.mountpoint == "/" for a in d.partitions):
        new = create(disk, free, 0, "/", root_fs, d)
        done.append(f"crea el sistema ({new.path}) con todo el espacio libre")
    return "Hecho: " + ", ".join(done) + "." if done else "Ya estaba todo lo necesario."


def needs_bios_boot(disk: Disk, d: DiskConfig) -> bool:
    """GRUB en BIOS sobre GPT necesita una partición «BIOS boot» de 1 MiB."""
    return disk.path in d.wipe or disk.table in ("gpt", "")


def has_bios_boot(disk: Disk, d: DiskConfig) -> bool:
    return any(p.type_guid == BIOS_BOOT_GUID for p in kept_partitions(disk, d)) or \
        any(n.device == disk.path and n.type_code == "ef02" for n in d.create)


def as_partitions(d: DiskConfig) -> dict[str, Partition]:
    """Las particiones nuevas como `Partition`, para que el plan las trate como las demás."""
    out = {}
    for n in d.create:
        out[n.path] = Partition(n.path, n.number, n.start, n.end - n.start + 1,
                                ESP_GUID if n.type_code == "ef00" else "", n.partuuid)
    return out


def changes(d: DiskConfig, disks: list[Disk]) -> list[str]:
    """Lo que se va a hacer, en frases cortas, para el resumen."""
    from .hardware import human_size
    lines = []
    for s in d.shrink:
        ss = next((dk.sector_size for dk in disks if dk.path == s.device), 512)
        lines.append(f"encoger {s.path} ({s.filesystem}) de "
                     f"{human_size((s.old_end - s.start + 1) * ss)} a "
                     f"{human_size((s.end - s.start + 1) * ss)}, conservando sus datos")
    lines += [f"vaciar {w} (tabla de particiones nueva: se borra todo)" for w in d.wipe]
    lines += [f"borrar {p}" for p in d.delete]
    by_path = {a.path: a for a in d.partitions}
    for n in d.create:
        ss = next((dk.sector_size for dk in disks if dk.path == n.device), 512)
        a = by_path.get(n.path)
        use = PURPOSE_NAMES.get(a.mountpoint, a.mountpoint) if a else "sin usar"
        name = f", etiqueta «{a.label}»" if a and a.label else ""
        lines.append(f"crear {n.path} de {human_size((n.end - n.start + 1) * ss)} → {use}{name}")
    created = {n.path for n in d.create}
    existing = {p.path: p for dk in disks for p in dk.partitions}
    esp = d.esp()
    for a in d.partitions:
        if a.path not in created:
            part = existing.get(a.path)
            what = "formatear como " + a.filesystem + ": se borra lo que tenga" if a.format \
                else "usar sin formatear, conservando sus datos"
            if a.mountpoint == "biosboot":
                what = "usar tal cual"
            if a.subvol:
                what += f"; subvolumen {a.subvol}"
            if a.label and (a.format or part is None or a.label != part.label):
                what += f"; etiqueta «{a.label}»"
            if a is esp and part is not None and not part.is_esp:
                what += "; marcar como partición EFI"
            lines.append(f"{a.path} → {PURPOSE_NAMES.get(a.mountpoint, a.mountpoint)} ({what})")
    return lines
