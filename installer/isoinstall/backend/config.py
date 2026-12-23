"""La configuración completa de una instalación.

La interfaz solo rellena un `InstallConfig`; el backend lo convierte en un plan y lo ejecuta.
Se puede exportar/importar en JSON para instalaciones desatendidas.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Literal

from .labels import label_error

DiskMode = Literal["auto", "alongside", "manual"]
Filesystem = Literal["ext4", "btrfs", "xfs"]
Bootloader = Literal["grub", "systemd-boot"]
Kernel = Literal["linux", "linux-lts", "linux-zen", "linux-mainline"]
Shell = Literal["bash", "zsh", "fish"]


@dataclass
class PartitionAssignment:
    """Particionado manual: qué hacer con una partición (ya existente o de las nuevas)."""

    path: str                       # /dev/sda3
    mountpoint: str                 # "/", "/home", "/efi", "/boot", "swap", "biosboot"
    format: bool = False
    filesystem: str = "ext4"        # ext4, btrfs, xfs, vfat, swap
    label: str = ""                 # vacío = la de serie al formatear, o la que ya tenga
    subvol: str = ""                # btrfs que se conserva: qué subvolumen montar (@home…)


@dataclass
class NewPartition:
    """Particionado manual: una partición que se creará al instalar."""

    device: str                     # /dev/sda
    number: int
    start: int                      # sectores
    end: int                        # sectores, incluido
    path: str                       # /dev/sda4
    partuuid: str = ""
    type_code: str = "8300"         # código de sgdisk


@dataclass
class ShrinkPartition:
    """Particionado manual: una partición que ya existe y se encoge moviendo SOLO su final.

    El principio no se mueve y los datos no se copian: es el caso seguro (lo mismo que hacen el
    Administrador de discos de Windows o el instalador de Ubuntu). Solo ntfs, ext4 y btrfs."""

    device: str                     # /dev/sda
    number: int
    path: str                       # /dev/sda3
    filesystem: str                 # ntfs, ext4 o btrfs
    start: int                      # sectores (no cambia)
    end: int                        # nuevo final, sectores, incluido
    old_end: int                    # final de ahora


@dataclass
class DiskConfig:
    mode: DiskMode = "auto"
    device: str = ""                # /dev/sda (auto y alongside)
    filesystem: Filesystem = "btrfs"
    snapshots: bool = True          # solo con btrfs
    swap: Literal["zram", "none"] = "zram"
    root_size_gib: int = 0          # alongside: 0 = todo el hueco libre más grande
    partitions: list[PartitionAssignment] = field(default_factory=list)  # manual
    # Manual, editor de particiones: discos que se vacían (GPT nueva), particiones que se
    # borran y particiones que se crean. Se aplican en ese orden, al instalar.
    wipe: list[str] = field(default_factory=list)
    delete: list[str] = field(default_factory=list)
    create: list[NewPartition] = field(default_factory=list)
    # Particiones que se encogen; se hace lo primero, antes de vaciar, borrar o crear nada.
    shrink: list[ShrinkPartition] = field(default_factory=list)

    def esp(self) -> PartitionAssignment | None:
        """Manual: la partición que hace de EFI. Con /efi y /boot a la vez, es /efi."""
        by_use = {a.mountpoint: a for a in self.partitions}
        boot = by_use.get("/boot")
        return by_use.get("/efi") or (boot if boot and boot.filesystem == "vfat" else None)

    def keeps_home(self) -> bool:
        """Manual: ¿/home va en una partición que ya tiene datos y no se formatea?"""
        return self.mode == "manual" and any(a.mountpoint == "/home" and not a.format
                                             for a in self.partitions)


@dataclass
class UserConfig:
    username: str = ""
    full_name: str = ""
    password: str = ""              # en claro solo en memoria; nunca se exporta
    password_hash: str = ""         # alternativa para JSON desatendido (chpasswd -e)
    sudo: bool = True


@dataclass
class InstallConfig:
    # Idioma y región
    ui_language: str = "es"
    locale: str = "es_ES.UTF-8"
    keymap: str = "es"              # consola (vconsole)
    xkb_layout: str = "es"          # X11/Wayland
    timezone: str = "Europe/Madrid"
    mirror_country: str = "Spain"

    disk: DiskConfig = field(default_factory=DiskConfig)

    # Sistema
    hostname: str = "archlinux"
    kernel: Kernel = "linux"
    bootloader: Bootloader = "grub"
    gpu_drivers: bool = True        # autodetectar y añadir drivers
    nvidia_driver: str = "auto"     # auto, open, 580xx, 470xx, nouveau
    desktop: str = "plasma"         # id de un perfil en profiles/
    # Ids del catálogo elegidos. None = todavía sin tocar → se usan los marcados de serie.
    software: list[str] | None = None
    extra_packages: list[str] = field(default_factory=list)  # paquetes sueltos (búsqueda libre)
    services: list[str] = field(default_factory=list)
    shell: Shell = "bash"

    # Usuarios
    user: UserConfig = field(default_factory=UserConfig)
    root_password: str = ""
    root_password_hash: str = ""
    lock_root: bool = True          # sin contraseña de root: la cuenta queda bloqueada

    # De la ISO (los rellena el builder en /etc/isoinstall/project.json)
    base: str = "arch"              # de qué distro sale la ISO: "arch" o "void" (ver distro.py)
    distro_name: str = "Arch Linux"
    distro_id: str = "arch"
    local_repo: str = ""            # ruta al repo local dentro de la ISO, si existe
    # Repo de pacman por internet con los programas propios (name, url, key, fingerprint): el
    # sistema instalado lo usa para actualizarlos. Vacío = no hay.
    remote_repo: dict = field(default_factory=dict)
    post_install_dir: str = "/etc/isoinstall/post.d"

    # --- JSON ---------------------------------------------------------------

    def to_json(self, include_secrets: bool = False) -> str:
        data = asdict(self)
        if not include_secrets:
            data["user"]["password"] = ""
            data["root_password"] = ""
        return json.dumps(data, indent=2, ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: dict) -> "InstallConfig":
        data = dict(data)
        disk = dict(data.pop("disk", {}))
        parts = [PartitionAssignment(**p) for p in disk.pop("partitions", [])]
        new = [NewPartition(**p) for p in disk.pop("create", [])]
        shrink = [ShrinkPartition(**p) for p in disk.pop("shrink", [])]
        user = UserConfig(**_known(UserConfig, data.pop("user", {})))
        cfg = cls(**_known(cls, data))
        cfg.disk = DiskConfig(**_known(DiskConfig, disk), partitions=parts, create=new,
                              shrink=shrink)
        cfg.user = user
        return cfg

    @classmethod
    def load(cls, path: str | Path) -> "InstallConfig":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    # --- validación ---------------------------------------------------------

    def validate(self, uefi: bool) -> list[str]:
        """Devuelve los errores (vacío = válida). Los textos van en español; la UI los traduce por clave."""
        errors: list[str] = []
        d = self.disk
        if d.mode in ("auto", "alongside") and not d.device:
            errors.append("Elige un disco.")
        if d.mode == "alongside" and not uefi:
            errors.append("La instalación junto a otro sistema necesita arranque UEFI.")
        if d.mode == "manual":
            mps = [p.mountpoint for p in d.partitions]
            if "/" not in mps:
                errors.append("Falta una partición montada en /.")
            if uefi and d.esp() is None:
                errors.append("Con UEFI hace falta una partición EFI (FAT32) montada en /efi o /boot.")
            if self.bootloader == "systemd-boot" and {"/efi", "/boot"} <= set(mps):
                errors.append("systemd-boot necesita el kernel en la partición EFI: quita la de "
                              "/boot o usa GRUB.")
            errors += [f"{p.path}: {e}" for p in d.partitions
                       if (e := label_error(p.filesystem, p.label))]
            if d.snapshots and any(p.mountpoint == "/" and not p.format for p in d.partitions):
                errors.append("Las snapshots necesitan formatear la partición del sistema (/).")
            dup = {m for m in mps if m not in ("swap", "biosboot") and mps.count(m) > 1}
            if dup:
                errors.append(f"Puntos de montaje repetidos: {', '.join(sorted(dup))}.")
        if d.snapshots and self.root_filesystem() != "btrfs":
            errors.append("Las snapshots necesitan btrfs en la raíz.")
        if self.base == "void":
            if self.bootloader != "grub":
                errors.append("En Void solo se puede usar GRUB.")
            if d.snapshots:
                errors.append("Las snapshots todavía no están disponibles en Void.")
        if self.bootloader == "systemd-boot" and not uefi:
            errors.append("systemd-boot solo funciona con UEFI.")
        if self.bootloader == "systemd-boot" and d.snapshots:
            errors.append("Arrancar desde snapshots necesita GRUB.")
        if not _valid_name(self.hostname, allow_dash=True):
            errors.append("Nombre de equipo no válido.")
        if not _valid_name(self.user.username, allow_dash=True) or self.user.username[:1].isdigit():
            errors.append("Nombre de usuario no válido (minúsculas, números, - y _).")
        if not (self.user.password or self.user.password_hash):
            errors.append("El usuario necesita contraseña.")
        if not self.lock_root and not (self.root_password or self.root_password_hash):
            errors.append("Pon contraseña de root o deja la cuenta bloqueada.")
        return errors

    def root_filesystem(self) -> str:
        if self.disk.mode == "manual":
            for p in self.disk.partitions:
                if p.mountpoint == "/":
                    return p.filesystem
            return ""
        return self.disk.filesystem


def _known(cls, data: dict) -> dict:
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in data.items() if k in names}


def _valid_name(name: str, allow_dash: bool) -> bool:
    import re
    pattern = r"^[a-z0-9_][a-z0-9_-]{0,31}$" if allow_dash else r"^[a-z0-9_]{1,32}$"
    return bool(re.match(pattern, name or ""))
