"""Particionar, formatear y montar. Devuelve el paso y la disposición resultante."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from .actions import TARGET, Cmd, Step
from .config import InstallConfig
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


def esp_mountpoint(cfg: InstallConfig) -> str:
    return "/boot" if cfg.bootloader == "systemd-boot" else "/efi"


def build_disk_step(cfg: InstallConfig, hw: Hardware, label: str = "root") -> tuple[Step, Layout]:
    step = Step("disk", "Preparar el disco")
    mode = cfg.disk.mode
    if mode == "auto":
        layout = _auto(step, cfg, hw, label)
    elif mode == "alongside":
        layout = _alongside(step, cfg, hw, label)
    elif mode == "manual":
        layout = _manual(step, cfg, hw)
    else:
        raise PlanError(f"Modo de disco desconocido: {mode}")
    return step, layout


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
                        "Reduce antes la otra partición desde su propio sistema.")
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
    _format_root(step, cfg, lay, label)
    _mount_root(step, cfg, lay)
    step.add(Cmd("mount", "--mkdir", "-o", "fmask=0077,dmask=0077", lay.esp, TARGET + lay.esp_mount))
    return lay


# --- manual: el usuario ya ha particionado (cfdisk) y asigna puntos de montaje ----------------


def _manual(step: Step, cfg: InstallConfig, hw: Hardware) -> Layout:
    lay = Layout(keeps_other_os=True)
    parts = cfg.disk.partitions
    known = {p.path: (d, p) for d in hw.disks for p in d.partitions}
    for a in parts:
        if a.path not in known:
            raise PlanError(f"No se encuentra la partición {a.path}.")
    root = next((a for a in parts if a.mountpoint == "/"), None)
    if root is None:
        raise PlanError("Falta la partición raíz (/).")
    disk, rp = known[root.path]
    lay.root, lay.root_fs, lay.root_partuuid, lay.boot_disk = root.path, root.filesystem, rp.partuuid, disk.path

    for a in parts:
        if a.mountpoint == "swap":
            if a.format:
                step.add(Cmd("mkswap", a.path, destructive=True))
            lay.swap.append(a.path)
        elif a.mountpoint in ("/efi", "/boot") and (a.filesystem == "vfat" or known[a.path][1].is_esp):
            lay.esp, lay.esp_mount = a.path, a.mountpoint
            if a.format:
                step.add(Cmd("mkfs.fat", "-F", "32", "-n", "EFI", a.path, destructive=True))
        elif a.format and a.mountpoint != "/":
            step.add(_mkfs(a.filesystem, a.path, ""))

    if root.format:
        _format_root(step, cfg, lay, "root")
        _mount_root(step, cfg, lay)
    else:
        step.add(Cmd("mount", root.path, TARGET))

    others = sorted((a for a in parts if a.mountpoint not in ("/", "swap")),
                    key=lambda a: a.mountpoint.count("/"))
    for a in others:
        opts = ("-o", "fmask=0077,dmask=0077") if a.path == lay.esp else ()
        step.add(Cmd("mount", "--mkdir", *opts, a.path, TARGET + a.mountpoint))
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
            return Cmd("mkfs.fat", "-F", "32", dev, destructive=True)
    raise PlanError(f"Sistema de ficheros no soportado: {fs}")


def _format_root(step: Step, cfg: InstallConfig, lay: Layout, label: str) -> None:
    step.add(_mkfs(lay.root_fs, lay.root, label))


def btrfs_subvolumes(cfg: InstallConfig) -> dict[str, str]:
    subs = dict(BTRFS_SUBVOLS)
    if cfg.disk.snapshots:
        subs[SNAPSHOTS_SUBVOL[0]] = SNAPSHOTS_SUBVOL[1]
    return subs


def _mount_root(step: Step, cfg: InstallConfig, lay: Layout) -> None:
    if lay.root_fs != "btrfs":
        step.add(Cmd("mount", lay.root, TARGET))
        return
    subs = btrfs_subvolumes(cfg)
    step.add(Cmd("mount", lay.root, TARGET))
    step.add(*(Cmd("btrfs", "subvolume", "create", f"{TARGET}/{name}") for name in subs))
    step.add(Cmd("umount", TARGET))
    lay.btrfs_subvol = "@"
    for name, mp in sorted(subs.items(), key=lambda kv: kv[1].count("/") if kv[1] != "/" else -1):
        target = TARGET if mp == "/" else TARGET + mp
        mkdir = () if mp == "/" else ("--mkdir",)
        step.add(Cmd("mount", *mkdir, "-o", f"{BTRFS_OPTS},subvol={name}", lay.root, target))
