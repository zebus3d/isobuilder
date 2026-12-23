"""Particionar, formatear y montar. Devuelve el paso y la disposición resultante."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

import json

from .actions import TARGET, Cmd, Guard, Step
from .config import InstallConfig
from . import guard
from .labels import DEFAULTS, default_label, relabel_cmd
from .hardware import GIB, Hardware, partition_path

ESP_SIZE = "+1G"
BTRFS_OPTS = "noatime,compress=zstd:1"
# subvolumen → punto de montaje
BTRFS_SUBVOLS = {"@": "/", "@home": "/home", "@var_log": "/var/log", "@cache": "/var/cache"}
SNAPSHOTS_SUBVOL = ("@snapshots", "/.snapshots")


class PlanError(Exception):
    """La configuración no se puede llevar a cabo en este hardware."""


@dataclass
class Layout:
    """Lo que el resto del plan necesita saber del disco ya preparado."""

    root: str = ""
    root_fs: str = ""
    root_partuuid: str = ""
    esp: str = ""
    esp_mount: str = ""             # /efi (GRUB) o /boot (systemd-boot)
    boot_disk: str = ""             # disco donde va GRUB en BIOS
    btrfs_subvol: str = ""          # "@" si la raíz va en subvolumen
    swap: list[str] = field(default_factory=list)
    keeps_other_os: bool = False    # dual boot: no tocar EFI/BOOT ni otros sistemas
    fallback_if_missing: bool = False   # crear EFI/BOOT/BOOTX64.EFI solo si no hay ninguno


def esp_mountpoint(cfg: InstallConfig) -> str:
    return "/boot" if cfg.bootloader == "systemd-boot" else "/efi"


def build_disk_step(cfg: InstallConfig, hw: Hardware, label: str = "root") -> tuple[Step, Layout]:
    step = Step("disk", "Preparar el disco")
    mode = cfg.disk.mode
    devices = _touched_disks(cfg)
    disks = [d for d in hw.disks if d.path in devices]
    # Lo primero: que los discos sigan siendo los que se leyeron (ver backend/guard.py).
    step.add(Guard("same-disks", guard.snapshot(disks),
                   "los discos y sus particiones siguen como se leyeron"))
    _release(step, cfg, hw)
    step.add(Guard("not-busy", json.dumps(_busy_targets(cfg, hw)),
                   "nada de lo que se va a borrar o formatear sigue en uso"))
    if mode == "auto":
        layout = _auto(step, cfg, hw, label)
    elif mode == "alongside":
        layout = _alongside(step, cfg, hw, label)
    elif mode == "manual":
        layout = _manual(step, cfg, hw)
    else:
        raise PlanError(f"Modo de disco desconocido: {mode}")
    return step, layout


def _touched_disks(cfg: InstallConfig) -> set[str]:
    """Los discos en los que se escribe algo (tabla o formato)."""
    d = cfg.disk
    if d.mode != "manual":
        return {d.device}
    from .hardware import partition_disk
    return set(d.wipe) | {n.device for n in d.create} | {s.device for s in d.shrink} | \
        {partition_disk(p) for p in d.delete} | {partition_disk(a.path) for a in d.partitions}


def _busy_targets(cfg: InstallConfig, hw: Hardware) -> dict:
    """Lo que no puede seguir en uso al empezar a escribir: discos enteros que se vacían y
    particiones que se borran, se encogen o se formatean."""
    d = cfg.disk
    if d.mode == "auto":
        return {"disks": [d.device], "parts": []}
    if d.mode == "alongside":
        return {"disks": [], "parts": []}       # solo se crea en el hueco libre
    created = {n.path for n in d.create}
    parts = list(d.delete) + [s.path for s in d.shrink] + \
        [a.path for a in d.partitions if a.format and a.path not in created]
    return {"disks": list(d.wipe), "parts": parts}


def _kernel_guard(step: Step, parts: dict[str, list[tuple[int, str]]]) -> None:
    """Tras cambiar la tabla: el kernel ve esas particiones donde la tabla dice."""
    if any(parts.values()):
        step.add(Guard("kernel-sees", json.dumps(parts),
                       "el kernel ve las particiones nuevas donde dice la tabla"))


def _clear_old_signatures(step: Step, paths: list[str]) -> None:
    """En una partición recién creada puede quedar la firma de lo que hubo antes en ese sitio
    (un LUKS, un btrfs, un RAID…) y confundir a blkid y al arranque. Se borran antes de formatear."""
    for path in paths:
        step.add(Cmd("wipefs", "-a", path, destructive=True))


def _release(step: Step, cfg: InstallConfig, hw: Hardware) -> None:
    """Suelta lo que el live tenga en uso de los discos que se van a tocar (montajes y swap):
    si no, sgdisk o mkfs fallarían a medias con «device busy». Si algo no se suelta, lo para la
    comprobación «not-busy» que va justo después."""
    devices = _touched_disks(cfg)
    for disk in hw.disks:
        if disk.path not in devices:
            continue
        for p in disk.partitions:
            if p.fstype == "swap":
                step.add(Cmd("swapoff", p.path, check=False))
            elif p.mountpoint:
                step.add(Cmd("umount", "-R", p.mountpoint, check=False))


# --- automático: borra el disco entero ---------------------------------------------------------


def _auto(step: Step, cfg: InstallConfig, hw: Hardware, label: str) -> Layout:
    dev = cfg.disk.device
    disk = hw.disk(dev)
    if disk is None:
        raise PlanError(f"No se encuentra el disco {dev}.")
    if disk.size < 20 * GIB:
        raise PlanError("El disco es demasiado pequeño (mínimo 20 GiB).")
    root_uuid = str(uuid.uuid4())
    lay = Layout(root=partition_path(dev, 2), root_fs=cfg.disk.filesystem,
                 root_partuuid=root_uuid, boot_disk=dev)
    step.add(Cmd("wipefs", "-af", dev, destructive=True),
             Cmd("sgdisk", "--zap-all", dev, destructive=True))
    if hw.uefi:
        lay.esp, lay.esp_mount = partition_path(dev, 1), esp_mountpoint(cfg)
        first = ("-n1:0:" + ESP_SIZE, "-t1:ef00", "-c1:EFI")
    else:
        first = ("-n1:0:+1M", "-t1:ef02", "-c1:BIOS")
    step.add(Cmd("sgdisk", *first, "-n2:0:0", "-t2:8304", f"-c2:{label}", f"-u2:{root_uuid}",
                 dev, destructive=True),
             Cmd("partprobe", dev, check=False),
             Cmd("udevadm", "settle"))
    _kernel_guard(step, {dev: [(1, partition_path(dev, 1)), (2, lay.root)]})
    _clear_old_signatures(step, [partition_path(dev, 1), lay.root])
    if lay.esp:
        step.add(Cmd("mkfs.fat", "-F", "32", "-n", "EFI", lay.esp, destructive=True))
    _format_root(step, cfg, lay, label)
    _mount_root(step, cfg, lay)
    if lay.esp:
        step.add(Cmd("mount", "--mkdir", "-o", "fmask=0077,dmask=0077", lay.esp, TARGET + lay.esp_mount))
    return lay


# --- junto a otro sistema: usa el hueco libre y la ESP existente -------------------------------


def _alongside(step: Step, cfg: InstallConfig, hw: Hardware, label: str) -> Layout:
    dev = cfg.disk.device
    disk = hw.disk(dev)
    if disk is None:
        raise PlanError(f"No se encuentra el disco {dev}.")
    if disk.table != "gpt":
        raise PlanError("Para instalar junto a otro sistema el disco debe usar GPT.")
    start, size = disk.largest_free
    need = (cfg.disk.root_size_gib or 0) * GIB
    if size * disk.sector_size < max(need, 20 * GIB):
        raise PlanError("No hay suficiente espacio libre (mínimo 20 GiB). "
                        "Haz sitio en el modo manual con «Encoger…» sobre la otra partición.")
    esp = disk.esp
    if esp is None:
        raise PlanError("No se encuentra la partición EFI del otro sistema.")
    if cfg.bootloader == "systemd-boot" and esp.size * disk.sector_size < 500 * 1024 * 1024:
        raise PlanError("La partición EFI existente es pequeña para systemd-boot: usa GRUB.")
    num = disk.next_partition_number()
    end = str(start + need // disk.sector_size - 1) if need else "0"
    root_uuid = str(uuid.uuid4())
    lay = Layout(root=partition_path(dev, num), root_fs=cfg.disk.filesystem, root_partuuid=root_uuid,
                 esp=esp.path, esp_mount=esp_mountpoint(cfg), boot_disk=dev, keeps_other_os=True)
    step.add(Cmd("sgdisk", f"-n{num}:{start}:{end}", f"-t{num}:8304", f"-c{num}:{label}",
                 f"-u{num}:{root_uuid}", dev, destructive=True),
             Cmd("partprobe", dev, check=False),
             Cmd("udevadm", "settle"))
    _kernel_guard(step, {dev: [(num, lay.root)]})
    _clear_old_signatures(step, [lay.root])
    _format_root(step, cfg, lay, label)
    _mount_root(step, cfg, lay)
    step.add(Cmd("mount", "--mkdir", "-o", "fmask=0077,dmask=0077", lay.esp, TARGET + lay.esp_mount))
    return lay


# --- manual: lo apuntado en el editor de particiones (o hecho con cfdisk) ----------------------


def _shrinks(step: Step, cfg: InstallConfig, hw: Hardware) -> list[str]:
    """Encoger particiones (solo su final), lo primero de todo: si falla, no se ha borrado ni
    creado nada más. Se vuelve a comprobar contra el disco real lo que apuntó el editor."""
    from .resize import RESIZABLE, shrink_cmds
    d = cfg.disk
    touched = []
    for s in d.shrink:
        disk, part = next(((dk, p) for dk in hw.disks for p in dk.partitions if p.path == s.path),
                          (None, None))
        if part is None or disk.path != s.device or part.number != s.number:
            raise PlanError(f"No se encuentra la partición {s.path} para encogerla.")
        if s.device in d.wipe or s.path in d.delete:
            raise PlanError(f"{s.path} se borra: no tiene sentido encogerla.")
        if s.filesystem not in RESIZABLE or (part.fstype or "").lower() != s.filesystem:
            raise PlanError(f"{s.path} tiene {part.fstype or 'nada reconocible'}: no se puede encoger.")
        if s.start != part.start or not (s.start < s.end < part.start + part.size - 1):
            raise PlanError(f"Encoger {s.path}: solo se puede mover su final, hacia atrás.")
        step.add(*shrink_cmds(s, disk.sector_size))
        touched.append(s.device)
    return touched


def _table_changes(step: Step, cfg: InstallConfig, hw: Hardware) -> None:
    """Encoger, vaciar discos, borrar y crear particiones, en ese orden; como lo apuntó el editor."""
    d = cfg.disk
    touched: list[str] = _shrinks(step, cfg, hw)
    for dev in d.wipe:
        step.add(Cmd("wipefs", "-af", dev, destructive=True),
                 Cmd("sgdisk", "--zap-all", dev, destructive=True),
                 Cmd("sgdisk", "-o", dev, destructive=True))
        touched.append(dev)
    # Crear o borrar con sgdisk en un disco MBR lo convertiría a GPT (y Windows en modo BIOS no
    # arrancaría): solo en GPT, en vacío o en lo que se vacía. La interfaz ya no lo deja; esto
    # es por si acaso.
    for dev in {n.device for n in d.create} | {dk.path for dk in hw.disks for p in dk.partitions
                                               if p.path in d.delete}:
        disk = hw.disk(dev)
        if disk is not None and disk.table not in ("gpt", "") and dev not in d.wipe:
            raise PlanError(f"{dev} usa MBR: para crear o borrar particiones hay que vaciarlo antes.")
    for path in d.delete:
        disk, part = next(((dk, p) for dk in hw.disks for p in dk.partitions if p.path == path),
                          (None, None))
        if part is None:
            raise PlanError(f"No se encuentra la partición {path}.")
        step.add(Cmd("sgdisk", f"-d{part.number}", disk.path, destructive=True))
        touched.append(disk.path)
    names = {**DEFAULTS, "biosboot": "BIOS"}
    uses = {a.path: a for a in d.partitions}
    esp = d.esp() if hw.uefi else None
    for n in d.create:
        use = uses.get(n.path)
        label = (use.label or names.get(use.mountpoint, "data")) if use else "data"
        code = "ef00" if esp and esp.path == n.path else n.type_code
        step.add(Cmd("sgdisk", f"-n{n.number}:{n.start}:{n.end}", f"-t{n.number}:{code}",
                     f"-c{n.number}:{label}", f"-u{n.number}:{n.partuuid}", n.device, destructive=True))
        touched.append(n.device)
    # La partición que hará de EFI tiene que estar marcada como tal o la placa puede no verla.
    # Solo cambia su tipo en la tabla, no sus datos. (sgdisk convertiría un disco MBR a GPT.)
    for disk in hw.disks:
        for p in disk.partitions:
            if esp and p.path == esp.path and not p.is_esp and p.path not in {n.path for n in d.create}:
                step.add(Cmd("sgdisk", f"-t{p.number}:ef00", disk.path) if disk.table == "gpt" else
                         Cmd("sfdisk", "--part-type", disk.path, str(p.number), "ef"))
                touched.append(disk.path)
    for dev in dict.fromkeys(touched):
        step.add(Cmd("partprobe", dev, check=False))
    if touched:
        step.add(Cmd("udevadm", "settle"))
    # Las que se van a formatear o montar, en los discos cuya tabla ha cambiado.
    used = {a.path for a in d.partitions}
    numbers = {p.path: (dk.path, p.number) for dk in hw.disks for p in dk.partitions} | \
        {n.path: (n.device, n.number) for n in d.create}
    check: dict[str, list[tuple[int, str]]] = {}
    for path in sorted(used):
        dev, num = numbers.get(path, ("", 0))
        if dev in touched:
            check.setdefault(dev, []).append((num, path))
    _kernel_guard(step, check)
    _clear_old_signatures(step, [n.path for n in d.create])


def _manual(step: Step, cfg: InstallConfig, hw: Hardware) -> Layout:
    from .partedit import as_partitions
    lay = Layout(keeps_other_os=True, fallback_if_missing=True)
    _table_changes(step, cfg, hw)
    parts = [a for a in cfg.disk.partitions if a.mountpoint != "biosboot"]
    gone = set(cfg.disk.delete) | {p.path for dk in hw.disks if dk.path in cfg.disk.wipe
                                   for p in dk.partitions}
    known = {p.path: (d, p) for d in hw.disks for p in d.partitions if p.path not in gone}
    for path, p in as_partitions(cfg.disk).items():
        dev = next(n.device for n in cfg.disk.create if n.path == path)
        known[path] = (hw.disk(dev), p)
    for a in parts:
        if a.path not in known:
            raise PlanError(f"No se encuentra la partición {a.path}.")
    root = next((a for a in parts if a.mountpoint == "/"), None)
    if root is None:
        raise PlanError("Falta la partición raíz (/).")
    disk, rp = known[root.path]
    lay.root, lay.root_fs, lay.root_partuuid, lay.boot_disk = root.path, root.filesystem, rp.partuuid, disk.path

    where = {a.path: a.mountpoint for a in parts}
    esp = cfg.disk.esp()
    if esp is not None:
        if cfg.bootloader == "systemd-boot":
            where[esp.path] = esp_mountpoint(cfg)       # systemd-boot busca el kernel en la EFI
        lay.esp, lay.esp_mount = esp.path, where[esp.path]

    for a in parts:
        label = a.label or default_label(a.mountpoint, a.filesystem)
        if a.mountpoint == "swap":
            lay.swap.append(a.path)
        if not a.format:
            # Se conserva: como mucho se le cambia la etiqueta.
            if a.label and a.label != known[a.path][1].label:
                if cmd := relabel_cmd(a.filesystem, a.path, a.label):
                    step.add(cmd)
        elif a.mountpoint == "swap":
            step.add(Cmd("mkswap", "-L", label, a.path, destructive=True))
        elif a.mountpoint != "/":
            step.add(_mkfs(a.filesystem, a.path, label))

    if root.format:
        _format_root(step, cfg, lay, root.label or default_label("/", root.filesystem))
        _mount_root(step, cfg, lay, {a.mountpoint for a in parts})
    else:
        opts = ("-o", f"subvol={root.subvol}") if root.subvol else ()
        step.add(Cmd("mount", *opts, root.path, TARGET))
        lay.btrfs_subvol = root.subvol

    others = sorted((a for a in parts if a.mountpoint not in ("/", "swap")),
                    key=lambda a: a.mountpoint.count("/"))
    for a in others:
        opts = ("-o", "fmask=0077,dmask=0077") if a.path == lay.esp else \
            ("-o", f"subvol={a.subvol}") if a.subvol and not a.format else ()
        step.add(Cmd("mount", "--mkdir", *opts, a.path, TARGET + where[a.path]))
    for s in lay.swap:
        step.add(Cmd("swapon", s))
    if hw.uefi and not lay.esp:
        raise PlanError("Con UEFI hace falta una partición EFI montada en /efi o /boot.")
    return lay


# --- comunes -----------------------------------------------------------------------------------


def _mkfs(fs: str, dev: str, label: str) -> Cmd:
    lab = ("-L", label) if label else ()
    match fs:
        case "ext4":
            return Cmd("mkfs.ext4", "-F", *lab, dev, destructive=True)
        case "btrfs":
            return Cmd("mkfs.btrfs", "-f", *lab, dev, destructive=True)
        case "xfs":
            return Cmd("mkfs.xfs", "-f", *lab, dev, destructive=True)
        case "vfat":
            name = ("-n", label) if label else ()
            return Cmd("mkfs.fat", "-F", "32", *name, dev, destructive=True)
    raise PlanError(f"Sistema de ficheros no soportado: {fs}")


def _format_root(step: Step, cfg: InstallConfig, lay: Layout, label: str) -> None:
    step.add(_mkfs(lay.root_fs, lay.root, label))


def btrfs_subvolumes(cfg: InstallConfig, own: set[str] = frozenset()) -> dict[str, str]:
    """`own`: puntos de montaje con partición propia. Ahí no va subvolumen: habría dos entradas
    para /home en el fstab y systemd montaría la primera (el subvolumen vacío)."""
    subs = {name: mp for name, mp in BTRFS_SUBVOLS.items()
            if mp == "/" or not any(mp == o or mp.startswith(o + "/") for o in own if o != "/")}
    if cfg.disk.snapshots:
        subs[SNAPSHOTS_SUBVOL[0]] = SNAPSHOTS_SUBVOL[1]
    return subs


def _mount_root(step: Step, cfg: InstallConfig, lay: Layout, own: set[str] = frozenset()) -> None:
    if lay.root_fs != "btrfs":
        step.add(Cmd("mount", lay.root, TARGET))
        return
    subs = btrfs_subvolumes(cfg, own)
    step.add(Cmd("mount", lay.root, TARGET))
    step.add(*(Cmd("btrfs", "subvolume", "create", f"{TARGET}/{name}") for name in subs))
    step.add(Cmd("umount", TARGET))
    lay.btrfs_subvol = "@"
    for name, mp in sorted(subs.items(), key=lambda kv: kv[1].count("/") if kv[1] != "/" else -1):
        target = TARGET if mp == "/" else TARGET + mp
        mkdir = () if mp == "/" else ("--mkdir",)
        step.add(Cmd("mount", *mkdir, "-o", f"{BTRFS_OPTS},subvol={name}", lay.root, target))
